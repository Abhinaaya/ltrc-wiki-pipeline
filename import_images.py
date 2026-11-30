"""
import_images.py -- find images that SciWiki cannot show, and (optionally) import
the free ones from English Wikipedia.

SciWiki loads Wikimedia Commons files through InstantCommons, so almost every
image of an article just works. It does NOT see files that exist only on
en.wikipedia itself (uploaded locally there, often under a fair-use claim or a
license Commons does not accept). Those links stay red unless the file is
uploaded to SciWiki.

    python import_images.py                      # report for the whole batch (read-only)
    python import_images.py --ids 30819,30833    # report for some articles
    python import_images.py --upload             # also upload the FREE ones (asks for the SciWiki password)

Rules
-----
* Nothing is uploaded unless --upload is given.
* A file marked non-free on en.wikipedia (fair use) is NEVER uploaded; it is only listed.
* Only extensions SciWiki accepts for upload (png, gif, jpg, jpeg, webp) are uploaded;
  anything else (svg, tif, ogg ...) is listed with the reason.
* The file description records the source URL, author and license text taken from
  en.wikipedia, so attribution is not lost. Check the licenses before running --upload:
  "free" here means "en.wikipedia does not flag it as non-free", not legal advice.
"""

import argparse
import csv
import getpass
import html
import os
import re
import sys

import requests

import config
from wiki_api import LoginError, SciWikiClient

EN_API = "https://en.wikipedia.org/w/api.php"
ALLOWED_UPLOAD_EXT = {".png", ".gif", ".jpg", ".jpeg", ".webp"}
USER_AGENT = "WikipediaToSciWikiImageImporter/1.0 (IIIT Hyderabad student project)"

_FILE_RE = re.compile(r"\[\[\s*(?:File|Image)\s*:\s*([^|\]\[\n]+)", re.IGNORECASE)
_GALLERY_RE = re.compile(r"(?m)^[ \t]*(?:File|Image)\s*:\s*([^|\n]+)")


def files_in(text):
    names = [n.strip().replace("_", " ") for n in _FILE_RE.findall(text) + _GALLERY_RE.findall(text)]
    return list(dict.fromkeys(names))


def _imageinfo(session, api, names, props):
    """{name: page dict}"""
    out = {}
    for i in range(0, len(names), 40):
        chunk = names[i:i + 40]
        r = session.post(api, data={
            "action": "query", "format": "json", "formatversion": "2", "prop": "imageinfo",
            "iiprop": props,
            "iiextmetadatafilter": "LicenseShortName|UsageTerms|Artist|Credit|NonFree|Restrictions|AttributionRequired",
            "titles": "|".join("File:" + n for n in chunk),
        }, timeout=60)
        r.raise_for_status()
        q = r.json().get("query", {})
        norm = {n["from"]: n["to"] for n in q.get("normalized", [])}
        pages = {p["title"]: p for p in q.get("pages", [])}
        for n in chunk:
            out[n] = pages.get(norm.get("File:" + n, "File:" + n), {})
    return out


def classify(name, sciwiki_page, en_page):
    """-> (status, detail). status in: ok | free-local | non-free | unsupported | not-found"""
    if sciwiki_page.get("imagerepository"):
        return "ok", sciwiki_page["imagerepository"]
    if en_page.get("missing") or not en_page.get("imagerepository"):
        return "not-found", "does not exist on SciWiki, Commons or en.wikipedia (wrong file name?)"
    info = (en_page.get("imageinfo") or [{}])[0]
    meta = info.get("extmetadata", {})
    nonfree = str(meta.get("NonFree", {}).get("value", "")).lower() in ("true", "1", "yes")
    license_name = meta.get("LicenseShortName", {}).get("value", "")
    ext = os.path.splitext(name)[1].lower()
    if nonfree or "fair use" in license_name.lower():
        return "non-free", f"non-free on en.wikipedia ({license_name or 'fair use'}); cannot be copied"
    if ext not in ALLOWED_UPLOAD_EXT:
        return "unsupported", f"{ext} files cannot be uploaded to SciWiki"
    return "free-local", license_name or "license not stated"


def description_text(name, en_page):
    info = (en_page.get("imageinfo") or [{}])[0]
    meta = info.get("extmetadata", {})

    def m(k):
        return re.sub(r"<[^>]+>", "", html.unescape(meta.get(k, {}).get("value", ""))).strip()

    return (
        "== Summary ==\n"
        f"Imported from English Wikipedia: https://en.wikipedia.org/wiki/File:{name.replace(' ', '_')}\n\n"
        f"* Author: {m('Artist') or 'see source page'}\n"
        f"* Credit: {m('Credit') or 'see source page'}\n"
        f"* License: {m('LicenseShortName') or 'see source page'}\n"
        f"* Terms: {m('UsageTerms') or 'see source page'}\n"
    )


def collect_names(ids):
    rows = list(csv.DictReader(open(config.ARTICLES_CSV, encoding="utf-8")))
    if ids:
        rows = [r for r in rows if r["article_id"] in ids]
    from sanitize import sanitize_with_report

    where = {}
    for r in rows:
        tr = config.TRANSLATED_DIR / f"{r['article_id']}.txt"
        raw = config.RAW_DIR / f"{r['article_id']}.txt"
        if not tr.exists():
            continue
        # the names that will actually be uploaded: after the sanitizer has
        # restored image names the translation rewrote
        clean, _ = sanitize_with_report(
            tr.read_text(encoding="utf-8"),
            raw_text=raw.read_text(encoding="utf-8") if raw.exists() else None,
            page_title=r["english_title"],
        )
        for n in files_in(clean):
            where.setdefault(n, set()).add(r["article_id"])
    return where


def main(argv=None, client=None, session=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ids", help="comma separated article IDs (default: the whole CSV)")
    ap.add_argument("--upload", action="store_true", help="upload the free local files to SciWiki")
    args = ap.parse_args(argv)

    session = session or requests.Session()
    session.headers["User-Agent"] = USER_AGENT
    where = collect_names(set(args.ids.split(",")) if args.ids else None)
    names = sorted(where)
    print(f"{len(names)} distinct image files referenced")

    sci = _imageinfo(session, config.SCIWIKI_API_URL, names, "url")
    missing = [n for n in names if not sci[n].get("imagerepository")]
    en = _imageinfo(session, EN_API, missing, "url|mime|size|extmetadata") if missing else {}

    results = {n: classify(n, sci[n], en.get(n, {})) for n in names}
    summary = {}
    for n, (st, detail) in results.items():
        summary[st] = summary.get(st, 0) + 1
        if st != "ok":
            print(f"  [{st:11s}] {n}  ({detail})  used in: {sorted(where[n])}")
    print("summary:", summary)

    if not args.upload:
        return 0

    todo = [n for n, (st, _) in results.items() if st == "free-local"]
    if not todo:
        print("nothing to upload")
        return 0
    if client is None:
        client = SciWikiClient(
            config.SCIWIKI_API_URL, config.SCIWIKI_USERNAME,
            password_provider=lambda: os.environ.get("SCIWIKI_PASSWORD") or getpass.getpass("SciWiki password: "),
        )
    try:
        client.login()
    except LoginError as e:
        print(f"LOGIN FAILED: {e}")
        return 1
    failed = 0
    for n in todo:
        info = (en[n].get("imageinfo") or [{}])[0]
        data = session.get(info["url"], timeout=120).content
        res = client.upload_file(n.replace(" ", "_"), data, f"Imported from English Wikipedia: File:{n}",
                                 description_text(n, en[n]))
        print(f"  upload {n}: {'OK' if res.ok else 'FAILED ' + res.code + ' ' + res.info}")
        failed += 0 if res.ok else 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
