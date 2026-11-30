# LTRC SciWiki Article Pipeline — Guide and Step-by-Step Process

**Purpose.** This document explains the scripts, the workflow and the exact steps for creating
articles on the LTRC SciWiki (https://ltrc.sciwiki.in) by importing English Wikipedia science articles
and translating them into a regional language (Telugu in the first batch). Following it, anyone on the
team can reuse the same scripts for another topic, another language or another article range and get the
same, consistent result.

**Core principle.** Content fidelity comes first. An upload that the API accepts is *not* a success unless
the page that is actually displayed contains the full text, images, formatting and references of the source
article. The pipeline therefore checks the rendered page, not just the API reply.

---

## 1. What the pipeline does (overview)

```
01_collect.py   → data/articles.csv              which articles to import (list + IDs)
02_download.py  → data/raw/<id>.txt              English wikitext (+ infobox converted to a table)
03_translate.py → data/translated/<id>.txt       Telugu text  +  <id>_title.txt (Telugu page title)
04_upload.py    → live pages on ltrc.sciwiki.in  sanitize → upload → read back → render check
```

Support modules (imported by the scripts above; you do not run them directly):

| File | Role |
|---|---|
| `config.py` | The only file you edit per run: topic, language, ID range, username, attribution text |
| `translate_protect.py` | Protects markup (references, images, categories, templates) from the translator and checks the result |
| `sanitize.py` | Converts Wikipedia markup into markup that works on SciWiki (the heart of the pipeline) |
| `template_handlers.py`, `cite_format.py`, `wikitext_utils.py` | Handlers for ~170 Wikipedia templates, citation formatter, safe wikitext parser |
| `wiki_api.py` | MediaWiki API client: login, CSRF-token handling, retries, edit/upload |
| `verify_render.py` | Renders a page with SciWiki's own parser and reports problems |
| `import_images.py` | Finds images SciWiki cannot show; imports the free-licensed ones |
| `tests/` | Offline test-suite (`python -m unittest discover -s tests`) |

Why a sanitizer is needed: SciWiki (MediaWiki 1.43) has the Cite, ParserFunctions, Scribunto and Math
extensions and loads Wikimedia Commons images (InstantCommons), but it has **none of Wikipedia's
templates or Lua modules**. An unconverted `{{cite journal …}}` or `{{reflist}}` shows as a red link and
loses its content, so every template is converted into plain markup before upload.

---

## 2. One-time setup

1. Install Python 3.10+ and open PowerShell in the project folder.
2. Create and activate a virtual environment, install libraries (**once** per computer / per new venv):
   ```powershell
   python -m venv venv
   venv\Scripts\activate
   pip install -r requirements.txt
   ```
   In every new PowerShell window only the `venv\Scripts\activate` line is needed.
3. Gemini key: put `GEMINI_API_KEY=<your own key>` in `.env` (never share it, never commit it; `.env` is git-ignored).
4. SciWiki account: use your own contributor account. **The password is never stored in any file.**
   `04_upload.py` asks for it when it logs in (or reads the `SCIWIKI_PASSWORD` environment variable of
   that PowerShell window for unattended runs).
5. Run the tests — they must end with `OK`:
   ```powershell
   python -m unittest discover -s tests
   ```

---

## 3. Configure a run (`config.py`)

| Setting | Meaning | Example |
|---|---|---|
| `TOPIC` | Wikipedia list page the articles are taken from | `"List_of_biomolecules"` |
| `TARGET_LANGUAGE` | Language to translate into | `"Telugu"` |
| `START_ID` / `END_ID` | Your assigned article-ID block (blocks of 5,000 per member, never overlapping) | `30801` / `30900` |
| `MAX_ARTICLES` | Articles per run (must fit the ID range) | `100` |
| `SCIWIKI_USERNAME` | Your wiki user name | `"Abhinaya"` |
| `ATTRIBUTION_TEMPLATE` | 3-line source/attribution footer added to every page (translate once) | see file |

For another language also change the few phrases in `template_handlers.LABELS` (e.g. "as of", MeSH caption).
In `01_collect.py`, `SKIP_VALID_ARTICLES` skips articles already collected in earlier batches.

---

## 4. Step-by-step process

Run from the project folder with the venv active.

### Step 1 — Collect the article list
```powershell
python 01_collect.py
```
Result: `data/articles.csv` (ID, English title, URL). Only real, non-disambiguation articles with enough text are kept.

### Step 2 — Download the English source
```powershell
python 02_download.py
```
Result: `data/raw/<id>.txt`. The infobox is converted into a table (with its image) and the raw infobox template is removed.
Needs the `beautifulsoup4` package (in `requirements.txt`). Re-running skips existing files (`--force` re-downloads).

### Step 3 — Translate
```powershell
python 03_translate.py
```
Result: `data/translated/<id>.txt` and `<id>_title.txt`. Safe to stop and re-run; finished chunks are skipped.
How it protects content:
- References, math/chem, **whole image links**, `[[Category:` prefixes, bare templates and gallery lines are replaced by placeholders before translation and put back afterwards.
- A dropped placeholder is re-inserted at its source position; a damaged or truncated chunk is retried; a chunk that still fails is retried in smaller pieces.
- Messages like `503 UNAVAILABLE … Retrying` are Google being busy — just wait. If an article prints `FAILED`, run the script once more.

### Step 4 — Dry run / preview (writes nothing)
```powershell
python 04_upload.py --preview
```
Shows, per article: what was repaired, which templates had no handler, what would be created/updated, and a render check by the wiki's own parser.
`data/sanitized/<id>.txt` is the exact text that would be uploaded — open it to review.

### Step 5 — Upload
```powershell
python 04_upload.py --live --ids 30801-30803     # test with 2–3 articles first, check them on the wiki
python 04_upload.py --live                       # then the whole batch (asks for the password)
python 04_upload.py --live --retry-failed        # retry only what failed
python 04_upload.py --live --update-existing     # replace our own earlier uploads that now differ
```
Safety rules built in: an existing page is **never** changed unless `--update-existing`; a page last edited by someone else needs
`--overwrite-foreign`; new pages use `createonly`; two article IDs with the same title are detected and the second is skipped;
an article that lost a large share of its text during conversion is refused (`content-loss guard`).
Login/token problems are recovered automatically (details in section 6). Progress is saved in `data/upload_state.json`.

### Step 6 — Verify the result
```powershell
python verify_render.py --live 30808 30865        # render live pages and check them
python import_images.py                           # images SciWiki cannot show (read-only report)
python import_images.py --upload                  # import free-licensed ones (never non-free)
```
A page passes when there are no Cite errors, no isolated `[n]` reference markers, a complete reference list, no red template/image links, no leaked markup, and categories are present.

---

## 5. What the converter guarantees (content fidelity)

- **Text, headings, lists, tables, bold/italic, sub/superscripts, formulas** are kept.
- **References:** inline `<ref>`, named and reused refs, groups, list-defined references (`{{reflist|refs=…}}`), `{{sfn}}`; every
  citation template (`cite web/journal/book/news/patent/biorxiv…`) keeps authors (incl. `vauthors`), dates, titles, journal/publisher,
  volume/issue/pages, DOI, PMID, PMC, ISBN, ISSN, arXiv, URL, archive URL/date and access date. Unknown parameters are appended, never dropped.
  (MediaWiki does not allow a `<ref>` inside a `<ref>`; such a citation is written inline in the note.)
- **Templates:** ~170 handlers (isbn, sm, gene, meshname, anchor, refbegin/refend, pdb, blockquote, columns-list, multiple image, as of, nuclide, GHS pictograms …). A template without a handler keeps all its meaningful parameter text; bare navboxes/maintenance tags are dropped **and listed in the report**.
- **Images:** kept as `[[File:…]]` (Commons images load through InstantCommons). File names rewritten or invented by the translator are restored from the English source; images dropped by the translator are re-inserted (English caption, flagged).
- **Categories:** Telugu category names under the English `Category:` prefix (a translated prefix is corrected; lost categories are re-added).
- **Unclosed `{{`** in the source is treated as plain text (it used to delete the rest of the article).

Things that cannot be preserved (listed in the report, see section 10): Wikipedia navboxes/sidebars, hatnotes, Lua-module output, audio files, non-free images that exist only on en.wikipedia.

---

## 6. Login / CSRF-token handling (why uploads no longer fail with `badtoken`)

The old script fetched one token at login and reused it for the whole batch; when the wiki dropped the session every later article failed.
`wiki_api.py` now: sends `assert=user` with every edit, refreshes the token on `badtoken`, logs in again on a lost session or an
anonymous token, sends the token as the last field, uses timeouts, and retries network errors, HTTP 429/5xx, `maxlag` and rate limits with back-off.
Errors that cannot be fixed by retrying (protected page, abuse filter, CAPTCHA, blocked) are reported with their API code and not retried blindly.

---

## 7. Recovering a partly failed batch

```powershell
python 04_upload.py --preview                  # shows new / identical / differing pages (read-only)
python 04_upload.py --live                     # creates ONLY pages that do not exist yet
python 04_upload.py --live --update-existing   # (optional) replace earlier uploads that had defects
```
Untranslated articles are listed as "not processable"; run `03_translate.py`, then upload again.

---

## 8. Troubleshooting

| Symptom | Cause / action |
|---|---|
| `Gemini dropped N protected piece(s)` | Handled automatically (re-inserted / retried / smaller pieces). If `FAILED`, run `03_translate.py` again |
| `503 UNAVAILABLE` from Gemini | Google busy; the script retries by itself |
| `LOGIN FAILED` | Wrong password / account problem; the password is never stored — retype it |
| `ACTION : FAILED - <code>` | MediaWiki API error code (e.g. `protectedpage`, `abusefilter-disallowed`, `captcha`); fix the cause, then `--retry-failed` |
| `content-loss guard` | The converter removed a lot of text; inspect `data/sanitized/<id>.txt`; override only with `--allow-content-loss` after checking |
| `RENDER CHECK:` lines | Page saved but has a display problem; fix and re-run with `--update-existing` |
| Red `File:` link | Image exists only on en.wikipedia; run `python import_images.py` |
| Same Telugu title as another article | Upload skips it to avoid overwriting; resolve with `05_fix_titles.py` or `--overwrite-foreign` after checking |

---

## 9. Reusing the workflow for a new topic or language

1. Copy the project folder (or pull the shared copy); do **not** copy `.env` or any password.
2. Edit `config.py` (topic, language, your ID block, username, attribution text); adjust `template_handlers.LABELS` for the language.
3. Run steps 1–6 above. Tests must pass first.
4. If the report lists a new, frequent template without handler, add a handler in `template_handlers.py` and a test in `tests/` — then all future batches benefit.

---

## 10. Known limitations

- Non-free images that exist only on en.wikipedia cannot be copied; `.ogg` media show as a link.
- Wikipedia navboxes, sidebars, hatnotes, PDB galleries and Lua-module output cannot be reproduced.
- Citation "bundle" templates whose data lives inside the Wikipedia template (e.g. `{{NUBASE2020}}`) keep only their arguments.
- `<ref group="lower-alpha">` footnotes show the group name until wiki admins add the matching messages.
- Link targets translated into Telugu may point at pages that do not exist yet (red links).

---

## 11. Quick reference — daily commands

```powershell
cd C:\Scikiwiki\wikipedia-sciwiki-pipeline
venv\Scripts\activate
python 01_collect.py ; python 02_download.py ; python 03_translate.py
python -m unittest discover -s tests
python 04_upload.py --preview
python 04_upload.py --live --ids 30801-30803
python 04_upload.py --live
python 04_upload.py --live --retry-failed
python verify_render.py --live <id> [<id> …]
```

**Security reminders:** never write the SciWiki password, Gemini key or session cookies into any file, message or document; `.env` stays local.
