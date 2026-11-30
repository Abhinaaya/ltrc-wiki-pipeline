"""
verify_render.py

Renders wikitext with SciWiki's own parser and checks the HTML for the
problems that a successful API upload does NOT reveal:

  * Cite errors                      (class "mw-ext-cite-error")
  * bare reference markers           ("[2]" in a paragraph of its own, which is
                                      what a mis-converted {{reflist|refs=}} shows)
  * reference markers without a list (no <ol class="references"> / fewer
                                      entries than markers)
  * red-link templates               (Template:Xxx that does not exist)
  * images that do not render        (red File: links, fewer <img> than links)
  * Lua / parser errors              (Script error, class="error")
  * leaked wikitext                  ({{ }} [[ ]] <ref> shown as text)

It is read-only: action=parse with text= renders without saving anything and
needs no login. Works on the sanitized text BEFORE upload (preview) and on a
live page AFTER upload (verification).

Usage:
    python verify_render.py 30808 30831          # sanitize data/translated/<id>.txt and render it
    python verify_render.py --live 30808         # render the page that is live on SciWiki now
    python verify_render.py --file some.txt
"""

import html as _html
import re
import sys

import requests

import config

USER_AGENT = "WikipediaToSciWikiVerifier/1.0 (read-only render check)"


def _session():
    s = requests.Session()
    s.headers["User-Agent"] = USER_AGENT
    return s


def _with_retries(fn, attempts=4):
    """Large POSTs occasionally get a reset connection / 5xx from the server;
    retry with backoff instead of aborting a whole verification run."""
    import time
    last = None
    for i in range(attempts):
        try:
            r = fn()
            if r.status_code in (429, 500, 502, 503, 504):
                raise requests.HTTPError(f"HTTP {r.status_code}", response=r)
            r.raise_for_status()
            return r
        except (requests.ConnectionError, requests.Timeout, requests.HTTPError) as e:
            last = e
            time.sleep(2 * (i + 1) ** 2)
    raise last


def render_wikitext(text, title="Verification sandbox", api_url=None, session=None, timeout=180):
    """Render wikitext without saving it. Returns the action=parse 'parse' dict."""
    session = session or _session()
    r = _with_retries(lambda: session.post(
        api_url or config.SCIWIKI_API_URL,
        data={
            "action": "parse",
            "format": "json",
            "formatversion": "2",
            "contentmodel": "wikitext",
            "title": title,
            "text": text,
            "prop": "text|categories|images|templates|parsewarnings",
            "disableeditsection": "1",
            "disablelimitreport": "1",
            "pst": "0",
        },
        timeout=timeout,
    ))
    data = r.json()
    if "error" in data:
        raise RuntimeError(f"parse failed: {data['error'].get('code')}: {data['error'].get('info')}")
    return data["parse"]


def render_live_page(title, api_url=None, session=None, timeout=180):
    session = session or _session()
    r = _with_retries(lambda: session.get(
        api_url or config.SCIWIKI_API_URL,
        params={
            "action": "parse", "format": "json", "formatversion": "2", "page": title,
            "prop": "text|categories|images|templates|wikitext|parsewarnings",
            "disableeditsection": "1", "disablelimitreport": "1",
        },
        timeout=timeout,
    ))
    data = r.json()
    if "error" in data:
        raise RuntimeError(f"parse failed: {data['error'].get('code')}: {data['error'].get('info')}")
    return data["parse"]


_MARKER_ONLY_P_RE = re.compile(
    # a paragraph consisting only of <sup class="reference">...</sup> markers; the
    # marker body may not run past its own </sup> (that matched real prose before)
    r"<p>\s*(?:<sup\b[^>]*class=\"[^\"]*\breference\b[^\"]*\"[^>]*>(?:(?!</sup>).)*</sup>\s*)+</p>",
    re.DOTALL,
)
_FILE_LINK_RE = re.compile(r"\[\[\s*(?:File|Image)\s*:", re.IGNORECASE)


def analyze(parse_result, wikitext=None):
    """Return {'ok': bool, 'problems': [str], 'stats': {...}}."""
    h = parse_result.get("text", "")
    if isinstance(h, dict):
        h = h.get("*", "")
    problems = []
    stats = {}

    cite_errors = re.findall(r'class="[^"]*mw-ext-cite-error[^"]*"[^>]*>(.*?)</', h, re.DOTALL)
    stats["cite_errors"] = len(cite_errors)
    for e in cite_errors[:5]:
        problems.append("Cite error: " + _html.unescape(re.sub(r"<[^>]+>", "", e))[:120])

    markers = len(re.findall(r'<sup[^>]*class="[^"]*\breference\b', h))
    # MediaWiki writes the underscore as "&#95;" inside these ids
    entries = len(re.findall(r'<li id="cite(?:_|&#95;)note-', h))
    stats["reference_markers"] = markers
    stats["reference_list_entries"] = entries
    orphan_paragraphs = len(_MARKER_ONLY_P_RE.findall(h))
    stats["marker_only_paragraphs"] = orphan_paragraphs
    if orphan_paragraphs:
        problems.append(
            f"{orphan_paragraphs} paragraph(s) contain nothing but reference markers "
            f"(the 'isolated [n]' symptom)"
        )
    if markers and not entries:
        problems.append("reference markers present but no reference list is rendered")
    elif markers and entries < 1:
        problems.append("reference list is empty")

    red_templates = sorted(set(re.findall(r'<a [^>]*class="new"[^>]*title="(Template:[^"]+?)(?: \(page does not exist\))?"', h)))
    stats["red_template_links"] = len(red_templates)
    for t in red_templates[:8]:
        problems.append(f"red template link: {_html.unescape(t)}")

    red_files = sorted(set(re.findall(r'<a [^>]*class="new"[^>]*title="((?:File|Image):[^"]+?)(?: \(page does not exist\))?"', h)))
    stats["red_file_links"] = len(red_files)
    for f in red_files[:8]:
        problems.append(f"image does not exist on SciWiki/Commons: {_html.unescape(f)}")

    imgs = len(re.findall(r"<img\b", h))
    stats["images_rendered"] = imgs
    if wikitext is not None:
        wanted = len(_FILE_LINK_RE.findall(wikitext)) + len(re.findall(r"(?m)^\s*(?:File|Image):", wikitext))
        stats["image_links_in_wikitext"] = wanted
        if wanted and imgs == 0:
            problems.append(f"{wanted} image link(s) in the wikitext but no image rendered")

    script_errors = len(re.findall(r'class="[^"]*scribunto-error|Script error', h))
    stats["script_errors"] = script_errors
    if script_errors:
        problems.append(f"{script_errors} Lua/Script error(s)")
    err_spans = len(re.findall(r'<(?:span|div|strong)[^>]*class="[^"]*\berror\b(?![^"]*cite)[^"]*"', h))
    stats["error_spans"] = err_spans
    if err_spans > cite_errors.__len__():
        problems.append(f"{err_spans} element(s) with class 'error'")

    visible = _html.unescape(re.sub(r"<style.*?</style>|<[^>]+>", "", h, flags=re.DOTALL))
    stats["visible_chars"] = len(visible.strip())
    # complete wikitext constructs showing as text (a chemical name such as
    # "2-[[4-[(2-amino..." legitimately contains brackets, so look for pairs)
    for pattern, label in (
        (r"\{\{[^{}\n]{1,100}\}\}", "{{template}}"),
        (r"\[\[[^\[\]\n]{1,120}\]\]", "[[link]]"),
        (r"<ref\b|<references\b", "<ref>"),
    ):
        mm = re.search(pattern, visible)
        if mm:
            problems.append(f"raw markup leaked into the page text: {label} e.g. {mm.group(0)[:60]!r}")
            break
    if "వర్గం:" in visible:
        problems.append("a 'వర్గం:' pseudo-category link is shown as text (categories were not created)")

    stats["categories"] = len(parse_result.get("categories", []))
    if wikitext is not None and re.search(r"\[\[\s*Category\s*:", wikitext, re.IGNORECASE) \
            and not stats["categories"]:
        problems.append("wikitext has [[Category:]] links but the page ended up in no category")

    return {"ok": not problems, "problems": problems, "stats": stats}


def _main(argv):
    from sanitize import sanitize_with_report
    import csv

    live = "--live" in argv
    args = [a for a in argv if not a.startswith("--")]
    session = _session()

    if "--file" in argv:
        path = args[0]
        text = open(path, encoding="utf-8").read()
        res = analyze(render_wikitext(text, session=session), text)
        print(path, "OK" if res["ok"] else "PROBLEMS", res["stats"])
        for p in res["problems"]:
            print("   -", p)
        return 0 if res["ok"] else 1

    rows = {r["article_id"]: r for r in csv.DictReader(open(config.ARTICLES_CSV, encoding="utf-8"))}
    worst = 0
    for aid in args:
        title_file = config.TRANSLATED_DIR / f"{aid}_title.txt"
        title = title_file.read_text(encoding="utf-8").strip() if title_file.exists() else aid
        if live:
            try:
                parsed = render_live_page(title, session=session)
            except RuntimeError as e:
                print(f"{aid} {title[:30]}: NOT LIVE ({e})")
                worst = 1
                continue
            text = parsed.get("wikitext", "")
            text = text.get("*", "") if isinstance(text, dict) else text
        else:
            tr = (config.TRANSLATED_DIR / f"{aid}.txt").read_text(encoding="utf-8")
            raw_path = config.RAW_DIR / f"{aid}.txt"
            raw = raw_path.read_text(encoding="utf-8") if raw_path.exists() else None
            text, _ = sanitize_with_report(tr, raw_text=raw, page_title=rows.get(aid, {}).get("english_title"))
            try:
                parsed = render_wikitext(text, title=title, session=session)
            except (RuntimeError, requests.RequestException) as e:
                # very large pages can time out on the server; report and go on
                print(f"{aid} {title[:30]}: COULD NOT RENDER ({type(e).__name__}: {str(e)[:100]})", flush=True)
                worst = 1
                continue
        res = analyze(parsed, text)
        print(f"{aid} {title[:30]}: {'OK' if res['ok'] else 'PROBLEMS'}  {res['stats']}")
        for p in res["problems"]:
            print("   -", p)
        worst = max(worst, 0 if res["ok"] else 1)
    return worst


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
