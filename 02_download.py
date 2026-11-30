import csv
import os
import re
import sys
import time
from urllib.parse import unquote

import requests
from bs4 import BeautifulSoup, NavigableString

import config


# ============================================================
# CONFIG
# ============================================================

API_URL = "https://en.wikipedia.org/w/api.php"

CSV_FILE = str(config.ARTICLES_CSV)
OUTPUT_DIR = str(config.RAW_DIR)

INFOBOX_TEMPLATES = ("chembox", "infobox", "drugbox")

# python 02_download.py --force   re-downloads existing files
FORCE = "--force" in sys.argv
def get_limit():
    if "--limit" in sys.argv:
        return int(sys.argv[sys.argv.index("--limit") + 1])
    return None

LIMIT = get_limit()

# Show the structure image inside the table, as [[File:...]].
# Needs InstantCommons enabled on your wiki ($wgUseInstantCommons = true;)
# or the file uploaded there. Only Commons-hosted images are used.
INCLUDE_IMAGE = True

TABLE_STYLE = (
    "float:right; clear:right; margin:0 0 1em 1.5em; "
    "width:300px; max-width:45%; font-size:90%"
)
HEADER_STYLE = "background:#f5e9b8; text-align:center"
LABEL_STYLE = "text-align:left; font-weight:normal; width:40%"

# Collapsed ("[show]") rows on Wikipedia: keep only the title, drop the
# hidden contents (they are not collapsed on SciWiki and clutter the box).
COLLAPSED_LABELS = ("available protein structures",)

HEADERS = {
    "User-Agent": (
        "WikipediaToSciWikiDownloader/1.0 "
        "(IIIT Hyderabad student project)"
    )
}

session = requests.Session()
session.headers.update(HEADERS)


# ============================================================
# API REQUEST WITH RETRY
# ============================================================

def api_request(params):
    for attempt in range(5):
        try:
            response = session.get(API_URL, params=params, timeout=30)

            if response.status_code == 429:
                wait_time = 5 * (attempt + 1)
                print(f"    Rate limited. Waiting {wait_time}s...")
                time.sleep(wait_time)
                continue

            response.raise_for_status()
            return response.json()

        except requests.RequestException as e:
            print(f"    Request error: {e}")
            if attempt < 4:
                time.sleep(3 * (attempt + 1))
            else:
                return None

    return None


# ============================================================
# DOWNLOAD RAW WIKITEXT
# ============================================================

def download_article(title):
    params = {
        "action": "query",
        "prop": "revisions",
        "titles": title,
        "rvprop": "content",
        "rvslots": "main",
        "redirects": "1",
        "format": "json",
        "formatversion": "2",
    }

    data = api_request(params)
    if data is None:
        return None

    pages = data.get("query", {}).get("pages", [])
    if not pages:
        return None

    page = pages[0]
    if page.get("missing"):
        return None

    revisions = page.get("revisions", [])
    if not revisions:
        return None

    return revisions[0].get("slots", {}).get("main", {}).get("content", "")


# ============================================================
# INFOBOX: rendered HTML -> right-floating wiki table
# ============================================================

def find_infobox(soup):
    for table in soup.find_all("table"):
        classes = " ".join(table.get("class", [])).lower()
        if "infobox" in classes or "chembox" in classes:
            return table
    return None


def find_structure_image(box):
    """Return (commons_file_name, row) for the main infobox image.

    `row` is the <tr> (direct row of the infobox) that contains the image,
    so the image can be placed where it is on Wikipedia (e.g. under the
    title), not always at the very top.
    Returns ("", None) if there is no usable Commons image.
    """
    for img in box.find_all("img"):
        try:
            width = int(img.get("width") or 0)
        except ValueError:
            width = 0
        if width < 100:
            continue

        src = img.get("src", "")
        if "/wikipedia/commons/" not in src:
            # Local en.wikipedia files (usually non-free) cannot be loaded
            # through InstantCommons.
            print(f"    ! Skipping image not hosted on Commons: {src}")
            continue

        # Best source of the file name: the link around the image
        link = img.find_parent("a")
        href = unquote(link.get("href", "")) if link else ""

        if "File:" in href:
            name = href.split("File:", 1)[1]
        else:
            parts = src.split("/")
            if "thumb" in parts:
                name = parts[parts.index("thumb") + 3]
            else:
                name = parts[-1]
            name = unquote(name)

        name = name.replace("_", " ")

        row = None
        for tr in img.find_parents("tr"):
            if tr.find_parent("table") is box:
                row = tr
                break

        return name, row

    return "", None


def inline_to_wikitext(box):
    """Turn <sub>, <sup> and external links into wikitext *inside the soup*,
    so they survive get_text() / stripped_strings.

      Fe<sub>2</sub>S<sub>2</sub>  ->  Fe<sub>2</sub>S<sub>2</sub> (kept)
      <a class="external" href=U>PF00111</a>  ->  [U PF00111]
    """
    for tag in box.find_all(["sub", "sup"]):
        tag.replace_with(
            NavigableString(f"<{tag.name}>{tag.get_text()}</{tag.name}>")
        )

    for a in box.find_all("a"):
        classes = " ".join(a.get("class", []))
        href = a.get("href", "")

        if "external" not in classes or not href:
            continue

        if href.startswith("//"):
            href = "https:" + href
        if not href.startswith("http"):
            continue

        text = a.get_text(" ", strip=True)
        if not text:
            continue

        href = (
            href.replace(" ", "%20")
            .replace("|", "%7C")
            .replace("]", "%5D")
        )
        a.replace_with(NavigableString(f"[{href} {text}]"))

    # Merge neighbouring text nodes: "Fe" + "<sub>2</sub>" + "S" -> one string,
    # otherwise stripped_strings would split the sentence at every <sub>.
    try:
        box.smooth()
    except AttributeError:
        pass  # very old BeautifulSoup (< 4.8): upgrade with pip


def strip_refs(text):
    return re.sub(r"\[\d+\]|\[[a-z]\]", "", text)


def clean(cell):
    text = cell.get_text(" ", strip=True)
    text = strip_refs(text)
    text = re.sub(r"\s+", " ", text).strip()
    return text.replace("|", "&#124;")


def clean_piece(s):
    s = strip_refs(s)
    s = re.sub(r"\s+", " ", s).strip()
    return s.replace("|", "&#124;")


def cell_lines(cell):
    """Cell text as a list of lines (honours <br> and <li>)."""
    for br in cell.find_all("br"):
        br.replace_with("\n")
    for li in cell.find_all("li"):
        li.insert_before("\n")

    text = cell.get_text("", strip=False)
    out = []
    for part in text.split("\n"):
        part = clean_piece(part)
        if part:
            out.append(part)
    return out


# Long machine-readable strings (InChI, SMILES)
CODE_LABELS = {"inchi", "smiles", "standard inchi", "inchikey"}


def get_infobox_table(title):
    data = None
    for _ in range(2):
        data = api_request({
            "action": "parse",
            "page": title,
            "prop": "text",
            "redirects": "1",
            "disableeditsection": "1",
            "format": "json",
            "formatversion": "2",
        })
        if data and "parse" in data:
            break
        time.sleep(2)

    if not data or "parse" not in data:
        return ""

    soup = BeautifulSoup(data["parse"]["text"], "html.parser")
    box = find_infobox(soup)
    if box is None:
        return ""

    # ---- image (must be located BEFORE <img> tags are removed) ----
    image_name, image_tr = ("", None)
    if INCLUDE_IMAGE:
        image_name, image_tr = find_structure_image(box)
        if not image_name:
            sizes = [
                (img.get("width"), (img.get("src") or "")[-60:])
                for img in box.find_all("img")
            ]
            print(f"    - No usable image in infobox. <img> tags seen: {sizes}")

    # ---- clean-up ----
    for tag in box.find_all(["img", "style", "script"]):
        tag.decompose()
    # only citation superscripts; real superscripts (g/cm<sup>3</sup>) stay
    for tag in box.select("sup.reference"):
        tag.decompose()
    for tag in box.select(".mw-editsection, .noprint, .reference, .navbar"):
        tag.decompose()

    inline_to_wikitext(box)

    lines = [f'{{| class="wikitable" style="{TABLE_STYLE}"']

    image_lines = []
    if image_name:
        image_lines = [
            "|-",
            '| colspan="2" style="text-align:center; background:#ffffff" | '
            f"[[File:{image_name}|frameless|250px]]",
        ]
        if image_tr is None:                 # row not found: put it on top
            lines.extend(image_lines)

    seen_header = False

    def add_row(label, value):
        lines.append("|-")
        lines.append(f'! style="{LABEL_STYLE}" | {label}')
        lines.append(f"| {value}")

    for tr in box.find_all("tr"):
        if tr.find_parent("table") is not box:      # nested tables
            continue

        # Put the image where it sits on Wikipedia (e.g. under the title)
        if image_lines and tr is image_tr:
            lines.extend(image_lines)

        cells = tr.find_all(["th", "td"], recursive=False)
        if not cells:
            continue

        # ---------------- single-cell rows ----------------
        if len(cells) == 1:
            cell = cells[0]

            # Real section header (Names, Identifiers, Properties...)
            if cell.name == "th":
                text = clean(cell)
                if text:
                    lines.append("|-")
                    lines.append(f'! colspan="2" style="{HEADER_STYLE}" | {text}')
                    seen_header = True
                continue

            # Image caption / title rows before the first header: skip
            if not seen_header:
                continue

            pieces = [clean_piece(s) for s in cell.stripped_strings]
            pieces = [p for p in pieces if p]
            if not pieces:
                continue

            if len(pieces) == 1:
                lines.append("|-")
                lines.append(f'| colspan="2" style="text-align:center" | {pieces[0]}')
                continue

            label, rest = pieces[0], pieces[1:]

            # Collapsed "[show]" block: keep only its title
            if label.lower().rstrip(":").strip() in COLLAPSED_LABELS:
                lines.append("|-")
                lines.append(
                    f'| colspan="2" style="text-align:center" | {label}'
                )
                continue

            if label.lower().rstrip(":") in CODE_LABELS:
                value = "<br />".join(
                    f'<code style="word-break:break-all">{p}</code>' for p in rest
                )
            else:
                value = " ".join(rest)

            add_row(label, value)
            continue

        # ---------------- label / value rows ----------------
        label = clean(cells[0])
        value = "<br />".join(l for c in cells[1:] for l in cell_lines(c))

        # JSmol "Interactive image" is a dead link on your wiki
        if "jsmol" in label.lower() or "interactive image" in value.lower():
            continue

        if label or value:
            add_row(label, value)

    lines.append("|}")

    if len(lines) <= 3 and not seen_header:
        return ""

    return "\n".join(lines)


# ============================================================
# REMOVE {{Chembox ...}} / {{Infobox ...}} FROM WIKITEXT
# ============================================================

def remove_infobox_templates(text):
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)

    lowered = text.lower()
    result = []
    i, n = 0, len(text)

    while i < n:
        if text.startswith("{{", i):
            head = lowered[i + 2:i + 40].lstrip()
            if head.startswith(INFOBOX_TEMPLATES):
                depth, j, closed = 0, i, False
                while j < n:
                    if text.startswith("{{", j):
                        depth += 1
                        j += 2
                    elif text.startswith("}}", j):
                        depth -= 1
                        j += 2
                        if depth == 0:
                            closed = True
                            break
                    else:
                        j += 1

                if closed:
                    i = j
                    continue

                print("    ! Unbalanced infobox braces, leaving it in place")

        result.append(text[i])
        i += 1

    return "".join(result)


# ============================================================
# MAIN
# ============================================================

def main():
    print("=" * 60)
    print("WIKIPEDIA ARTICLE DOWNLOADER")
    print("=" * 60)

    if FORCE:
        print("--force enabled: existing files will be overwritten")

    os.makedirs(OUTPUT_DIR, exist_ok=True)

    with open(CSV_FILE, "r", encoding="utf-8") as file:
        articles = list(csv.DictReader(file))

    if LIMIT:
        articles = articles[:LIMIT]
        print(f"--limit {LIMIT}: only processing the first {LIMIT} articles")

    print(f"\nFound {len(articles)} articles in CSV.")

    successful = 0
    failed = 0
    no_infobox = 0

    for index, article in enumerate(articles, start=1):
        article_id = article["article_id"]
        title = article["english_title"]

        output_file = os.path.join(OUTPUT_DIR, f"{article_id}.txt")

        print()
        print(f"[{index}/{len(articles)}] {article_id} | {title}")

        if os.path.exists(output_file) and not FORCE:
            print("    ✓ Already downloaded — skipping")
            successful += 1
            continue

        content = download_article(title)

        if content is None:
            print("    ✗ Download failed")
            failed += 1
            continue

        time.sleep(1)

        infobox = get_infobox_table(title)

        # Always strip the raw template so its params never leak into translation
        content = remove_infobox_templates(content).lstrip()

        if infobox:
            content = infobox + "\n\n" + content
            print("    ✓ Infobox converted to table")
        else:
            no_infobox += 1
            print("    - No infobox table built (raw template removed anyway)")

        with open(output_file, "w", encoding="utf-8") as file:
            file.write(content)

        print(f"    ✓ Saved ({len(content):,} characters)")
        successful += 1

        time.sleep(1)

    print()
    print("=" * 60)
    print("DOWNLOAD FINISHED")
    print("=" * 60)
    print(f"Successful   : {successful}")
    print(f"Failed       : {failed}")
    print(f"No infobox   : {no_infobox}")
    print(f"Files saved  : {OUTPUT_DIR}/")


if __name__ == "__main__":
    main()