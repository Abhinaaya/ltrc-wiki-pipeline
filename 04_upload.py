"""
04_upload.py -- sanitize the translated articles and upload them to SciWiki.

    python 04_upload.py                        # DRY RUN: nothing is written (default)
    python 04_upload.py --preview              # dry run + render each page with SciWiki's parser and check it
    python 04_upload.py --live                 # really upload (asks for the SciWiki password)
    python 04_upload.py --live --retry-failed  # only the articles that failed last time
    python 04_upload.py --live --ids 30852-30861,30866
    python 04_upload.py --live --update-existing   # also replace pages we saved earlier that now differ

Safety rules
------------
* A page that already exists is NEVER touched unless --update-existing (our
  own earlier uploads whose text differs) or --overwrite-foreign (pages whose
  last editor is somebody else) is given. A page whose live text already equals
  what we would upload is skipped, so re-running costs nothing.
* New pages are created with createonly, so a race with another editor cannot
  clobber anything.
* Two article IDs that translate to the same SciWiki title are reported and the
  second one is skipped (it would overwrite the first).
* After every save the page is read back and compared with what was sent, and
  (unless --no-render-check) rendered by the wiki and checked for Cite errors,
  bare "[n]" markers, red template/image links and leaked markup.
* Progress is written to data/upload_state.json after every article, so an
  interrupted run can be resumed. Passwords/tokens are never printed or stored.
"""

import argparse
import csv
import getpass
import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime, timezone

import config
from sanitize import content_retention, sanitize_with_report
from verify_render import analyze, render_wikitext
from wiki_api import LoginError, SciWikiClient, normalize_for_compare

# ============================================================
# CONFIG (command-line options override these)
# ============================================================

API_URL = config.SCIWIKI_API_URL
USERNAME = config.SCIWIKI_USERNAME

# True = nothing is uploaded. Pass --live to upload.
DRY_RUN = True

# TEST_MODE restricts processing to the IDs in TEST_ARTICLES.
TEST_MODE = False
TEST_ARTICLES = ["30801", "30802", "30803"]

ARTICLES_CSV = config.ARTICLES_CSV
TRANSLATED_DIR = config.TRANSLATED_DIR
RAW_DIR = config.RAW_DIR
SANITIZED_DIR = config.DATA_DIR / "sanitized"
STATE_FILE = config.DATA_DIR / "upload_state.json"
LOG_FILE = config.DATA_DIR / "upload_log.jsonl"

MAX_ARTICLES = config.MAX_ARTICLES
DELAY_SECONDS = 1.0

_INVALID_TITLE_RE = re.compile(r"[#<>\[\]|{}\n]|^\s|\s$|^:|_{2,}")

# content-loss guard (see content_retention in sanitize.py). Set from --allow-content-loss.
ALLOW_CONTENT_LOSS = False
MIN_LETTER_RETENTION = 0.85     # share of translated letters that must survive
MIN_CHAR_RETENTION = 0.40       # share of characters (articles > 5,000 chars)


# ============================================================
# Reading inputs
# ============================================================

def get_telugu_title(article_id):
    title_file = TRANSLATED_DIR / f"{article_id}_title.txt"
    if not title_file.exists():
        print(f"ERROR: Translated title file not found: {title_file}")
        return None
    title = title_file.read_text(encoding="utf-8").strip()
    if not title:
        print(f"ERROR: Translated title file is empty: {title_file}")
        return None
    return title


def build_content(translated_text, english_title):
    attribution = config.ATTRIBUTION_TEMPLATE.format(
        english_title=english_title,
        english_title_url="https://en.wikipedia.org/wiki/" + english_title.replace(" ", "_"),
    )
    return translated_text.rstrip() + "\n\n" + attribution.strip()


def edit_summary(english_title):
    return (
        f"ఇంగ్లీష్ వికీపీడియాలోని “{english_title}” వ్యాసానికి తెలుగు అనువాదం"
    )


def prepare_article(article_id, english_title):
    """-> (title, content, report) or (None, reason, None)."""
    translated_file = TRANSLATED_DIR / f"{article_id}.txt"
    if not translated_file.exists():
        return None, "translation file not found (run 03_translate.py)", None
    title = get_telugu_title(article_id)
    if title is None:
        return None, "translated title missing", None
    if _INVALID_TITLE_RE.search(title) or len(title.encode("utf-8")) > 250:
        return None, f"title is not a valid wiki title: {title!r}", None
    translated_text = translated_file.read_text(encoding="utf-8")
    if not translated_text.strip():
        return None, "translated article is empty", None
    raw_file = RAW_DIR / f"{article_id}.txt"
    raw_text = raw_file.read_text(encoding="utf-8") if raw_file.exists() else None
    clean, report = sanitize_with_report(translated_text, raw_text=raw_text, page_title=english_title)
    if not clean.strip():
        return None, "sanitizer produced an empty article", None
    # content-loss guard: never publish an article that lost a large share of its text
    kept = content_retention(translated_text, clean)
    if not ALLOW_CONTENT_LOSS and (kept["letters"] < MIN_LETTER_RETENTION or
                                   (len(translated_text) > 5000 and kept["chars"] < MIN_CHAR_RETENTION)):
        return None, (f"content-loss guard: only {kept['letters']:.0%} of the translated letters and "
                      f"{kept['chars']:.0%} of the characters survived sanitizing "
                      f"(pass --allow-content-loss after checking data/sanitized/{article_id}.txt)"), None
    content = build_content(clean, english_title)
    SANITIZED_DIR.mkdir(parents=True, exist_ok=True)
    (SANITIZED_DIR / f"{article_id}.txt").write_text(clean, encoding="utf-8")
    return title, content, report


# ============================================================
# State (crash-safe progress file; contains no secrets)
# ============================================================

def load_state():
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except ValueError:
            print(f"WARNING: {STATE_FILE} is corrupt; starting a new state file")
    return {}


def save_state(state):
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, STATE_FILE)


def log_event(event):
    event = dict(event, ts=datetime.now(timezone.utc).isoformat(timespec="seconds"))
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")


def sha1(text):
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


# ============================================================
# Selecting the articles
# ============================================================

def parse_ids(spec):
    ids = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            ids.extend(str(i) for i in range(int(a), int(b) + 1))
        else:
            ids.append(part)
    return ids


def select_rows(rows, args, state):
    if args.ids:
        wanted = set(parse_ids(args.ids))
        rows = [r for r in rows if str(r["article_id"]) in wanted]
    elif TEST_MODE:
        wanted = set(TEST_ARTICLES)
        rows = [r for r in rows if str(r["article_id"]) in wanted]
        print(f"TEST_MODE enabled -- restricting to: {TEST_ARTICLES}")
    else:
        rows = rows[:MAX_ARTICLES]
    if args.retry_failed:
        failed = {i for i, s in state.items() if s.get("status") == "failed"}
        rows = [r for r in rows if str(r["article_id"]) in failed]
    if args.limit:
        rows = rows[:args.limit]
    return rows


def title_owners():
    """title -> [article ids] over ALL translated titles (earlier batches too)."""
    owners = {}
    for p in TRANSLATED_DIR.glob("*_title.txt"):
        t = p.read_text(encoding="utf-8").strip()
        if t:
            owners.setdefault(t[:1].upper() + t[1:], []).append(p.name.split("_")[0])
    return owners


# ============================================================
# Main
# ============================================================

def parse_args(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--live", action="store_true", help="really upload (default is a dry run)")
    ap.add_argument("--dry-run", action="store_true", help="force a dry run")
    ap.add_argument("--preview", action="store_true",
                    help="render each page with the wiki parser and check it (read-only, no login)")
    ap.add_argument("--ids", help="comma separated IDs / ranges, e.g. 30852-30861,30866")
    ap.add_argument("--limit", type=int, help="process at most N articles")
    ap.add_argument("--retry-failed", action="store_true", help="only articles marked failed in the state file")
    ap.add_argument("--update-existing", action="store_true",
                    help="replace our own earlier uploads whose text differs from the new output")
    ap.add_argument("--overwrite-foreign", action="store_true",
                    help="allow replacing pages whose last editor is not this account (use with care)")
    ap.add_argument("--allow-content-loss", action="store_true",
                    help="publish even if the sanitizer removed a large share of the translated text")
    ap.add_argument("--no-verify", action="store_true", help="skip reading the saved page back")
    ap.add_argument("--no-render-check", action="store_true", help="skip rendering the saved page")
    ap.add_argument("--delay", type=float, default=DELAY_SECONDS, help="seconds between edits")
    return ap.parse_args(argv)


def main(argv=None, client=None):
    global ALLOW_CONTENT_LOSS
    args = parse_args(argv)
    ALLOW_CONTENT_LOSS = args.allow_content_loss
    live = (args.live or not DRY_RUN) and not args.dry_run

    errors = config.validate()
    if errors:
        print("CONFIG ERROR:")
        for e in errors:
            print(f"  - {e}")
        return 2

    print("=" * 70)
    print("SCIWIKI UPLOADER")
    print("=" * 70)
    print(f"Target language : {config.TARGET_LANGUAGE}")
    print(f"SciWiki user    : {USERNAME}")
    print(f"Mode            : {'LIVE - pages WILL be written' if live else 'DRY RUN - nothing is written'}")

    if not ARTICLES_CSV.exists():
        print(f"\nERROR: CSV not found: {ARTICLES_CSV}")
        return 2
    with open(ARTICLES_CSV, "r", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))

    state = load_state()
    rows = select_rows(rows, args, state)
    print(f"Articles to process: {len(rows)}")

    # ---- connect (reads need no login; writes do) ----
    if client is None:
        client = SciWikiClient(
            API_URL, USERNAME,
            password_provider=lambda: os.environ.get("SCIWIKI_PASSWORD") or getpass.getpass("SciWiki password: "),
            log=print,
        )
    if live:
        try:
            who = client.login()
        except LoginError as e:
            print(f"\nLOGIN FAILED: {e}")
            return 1
        print(f"LOGIN SUCCESSFUL as {who}")

    # ---- prepare everything first, then look at what is live ----
    owners = title_owners()
    prepared = {}
    skipped = {}
    for row in rows:
        aid = str(row["article_id"])
        try:
            title, content, report = prepare_article(aid, str(row["english_title"]))
        except Exception as e:      # one broken article must never stop the whole batch
            title, content, report = None, f"sanitizer/preparation error: {type(e).__name__}: {e}"[:200], None
        if title is None:
            skipped[aid] = content
            continue
        prepared[aid] = (title, content, report, str(row["english_title"]))

    try:
        existing = client.get_pages([p[0] for p in prepared.values()])
    except Exception as e:  # reading is best-effort in a dry run
        if live:
            print(f"ERROR: could not read the current wiki state: {e}")
            return 1
        print(f"WARNING: could not read the current wiki state ({e}); treating all pages as unknown")
        existing = {}

    counts = {"created": 0, "updated": 0, "unchanged": 0, "would_create": 0, "would_update": 0,
              "kept_existing": 0, "skipped": 0, "failed": 0, "render_problems": 0}
    failed_ids = []
    seen_titles = {}

    for index, (aid, (title, content, report, english_title)) in enumerate(prepared.items(), start=1):
        print("\n" + "=" * 70)
        print(f"[{index}/{len(prepared)}] {aid} - {english_title}")
        print(f"SCIWIKI PAGE  : {title}")

        _print_report(report)
        if args.preview:
            _preview(title, content)

        # -- title collision -----------------------------------------------
        key = title[:1].upper() + title[1:]
        owner_ids = owners.get(key, [aid])
        if seen_titles.get(key) not in (None, aid):
            print(f"ACTION        : SKIPPED - same title as {seen_titles[key]} in this run")
            counts["skipped"] += 1
            continue
        seen_titles[key] = aid
        others = [o for o in owner_ids if o != aid]
        page = existing.get(title, {"exists": False})
        if others:
            print(f"NOTE          : title is also used by article ID(s) {others}")
            if page.get("exists") and not args.overwrite_foreign:
                print("ACTION        : SKIPPED - the page exists and another article ID translates to the same "
                      "title; replacing it could destroy a different article (--overwrite-foreign to force)")
                counts["skipped"] += 1
                continue

        same = page.get("exists") and normalize_for_compare(page.get("content", "")) == normalize_for_compare(content)

        # -- decide ------------------------------------------------------------
        if page.get("exists"):
            if same:
                print("ACTION        : UNCHANGED - live page already has exactly this text")
                counts["unchanged"] += 1
                _record(state, aid, title, "done", note="already identical", content=content)
                continue
            ours = page.get("user") == USERNAME
            if not ours and not args.overwrite_foreign:
                print(f"ACTION        : SKIPPED - page exists and was last edited by {page.get('user')!r}, "
                      f"not {USERNAME!r} (use --overwrite-foreign to replace it)")
                counts["skipped"] += 1
                continue
            if not args.update_existing and ours:
                print(f"ACTION        : KEPT EXISTING page (live {len(page['content']):,} chars vs new "
                      f"{len(content):,}); re-run with --update-existing to replace it")
                counts["kept_existing"] += 1
                continue
            action = "update"
        else:
            action = "create"

        if not live:
            print(f"ACTION        : DRY RUN - would {action} this page")
            counts["would_create" if action == "create" else "would_update"] += 1
            continue

        # -- write -------------------------------------------------------------
        try:
            result = client.edit(title, content, edit_summary(english_title), createonly=(action == "create"),
                                 baserevid=page.get("revid") if action == "update" else None)
        except LoginError as e:
            print(f"ACTION        : ABORTED - cannot log in again: {e}")
            _record(state, aid, title, "failed", code="login", info=str(e)[:200], content=content)
            counts["failed"] += 1
            failed_ids.append(aid)
            break
        if result.retried:
            print(f"NOTE          : recovered from {result.retried} after {result.attempts} attempt(s)")
        if not result.ok:
            print(f"ACTION        : FAILED - {result.code}: {result.info}")
            _record(state, aid, title, "failed", code=result.code, info=result.info, content=content,
                    attempts=result.attempts)
            counts["failed"] += 1
            failed_ids.append(aid)
            time.sleep(args.delay)
            continue

        verified = None
        if not args.no_verify:
            try:
                verified = client.verify_saved(title, content)
            except Exception as e:     # the edit itself succeeded; do not abort the batch
                print(f"NOTE          : could not read the page back ({type(e).__name__})")
        render_problems = []
        if not args.no_render_check:
            render_problems = _check_live_render(client, title, content)
        if verified is False:
            print("ACTION        : SAVED BUT the stored text differs from what was sent!")
        else:
            print(f"ACTION        : {'UPDATED' if action == 'update' else 'UPLOADED'}"
                  f"{'' if verified is None else ' (read back and identical)'}")
        if render_problems:
            counts["render_problems"] += 1
            for p in render_problems:
                print(f"   RENDER CHECK: {p}")
        counts["created" if action == "create" else "updated"] += 1
        _record(state, aid, title, "done" if verified is not False else "failed",
                revid=result.revid, content=content, render_problems=render_problems,
                code="" if verified is not False else "text-mismatch")
        time.sleep(args.delay)

    # ---- summary ----------------------------------------------------------------
    print("\n" + "=" * 70)
    print("PROCESS FINISHED")
    for k, v in counts.items():
        if v:
            print(f"{k:16s}: {v}")
    if skipped:
        print(f"not processable : {len(skipped)}")
        for aid, why in skipped.items():
            print(f"   {aid}: {why}")
    if failed_ids:
        print("failed IDs (retry with:  python 04_upload.py --live --retry-failed):")
        print("   " + ",".join(failed_ids))
    print(f"client stats    : {client.stats}")
    print("=" * 70)
    return 1 if counts["failed"] else 0


def _print_report(report):
    r = report.as_dict()
    if r["repairs"]:
        print("REPAIRS       : " + ", ".join(f"{k}={v}" for k, v in sorted(r["repairs"].items())))
    if r["unhandled"]:
        print("NO HANDLER    : " + ", ".join(f"{k}x{v}" for k, v in sorted(r["unhandled"].items())[:12])
              + "  (parameter text kept)")
    if r["dropped_content"]:
        print("DROPPED TEXT  : " + "; ".join(f"{n}: {t[:60]}" for n, t in r["dropped_content"][:5]))
    for w in r["warnings"][:5]:
        print(f"WARNING       : {w}")


def _record(state, aid, title, status, *, code="", info="", revid=0, content="", note="",
            attempts=1, render_problems=None):
    state[aid] = {
        "title": title, "status": status, "code": code, "info": info, "revid": revid,
        "sha1": sha1(content), "chars": len(content), "note": note, "attempts": attempts,
        "render_problems": render_problems or [],
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    save_state(state)
    log_event({"id": aid, "title": title, "status": status, "code": code, "revid": revid})


def _preview(title, content):
    try:
        res = analyze(render_wikitext(content, title=title), content)
    except Exception as e:
        print(f"PREVIEW       : could not render ({e})")
        return
    print(f"PREVIEW       : {'OK' if res['ok'] else 'PROBLEMS'}  {res['stats']}")
    for p in res["problems"]:
        print(f"   - {p}")


def _check_live_render(client, title, content):
    try:
        from verify_render import render_live_page
        parsed = render_live_page(title, api_url=client.api_url)
        return analyze(parsed, content)["problems"]
    except Exception as e:
        return [f"render check could not run: {e}"]


if __name__ == "__main__":
    sys.exit(main())
