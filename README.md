# Wikipedia → SciWiki Translation Pipeline

> **Why this project matters to me.** Most good science writing online is in English. This pipeline
> takes real Wikipedia science articles and turns them into Telugu pages on the LTRC SciWiki, with the
> text, the pictures, the formulas and every reference carried across, so that someone who thinks in
> Telugu can read about enzymes, hormones or chemistry in their own language. Getting there meant
> chasing down some very odd problems (one missing bracket in a source article once wiped out most of a
> page), and seeing a long article finally appear complete, with its citations in the right place, was
> the best part of the work. I hope it is as useful to the next person as it was exciting to build.
> A step-by-step guide is in [`docs/`](docs/).

Collects Wikipedia articles under a chosen topic, translates them into a
regional language with Gemini, converts the wikitext so it renders correctly on
a SciWiki MediaWiki install (no red-linked templates, no broken citations, no
lost images), uploads it, and **checks the rendered page** — a successful API
response alone does not prove the page is complete.

Each team member runs their own copy of this pipeline against their own
topic, their own target language, and their own assigned article ID range.

## Pipeline

```
01_collect.py    Find N substantive articles under your chosen topic
       |         -> data/articles.csv
       v
02_download.py   Download the raw English wikitext for each article
       |         -> data/raw/{id}.txt
       v
03_translate.py  Translate each article with Gemini, generate its title.
       |         Markup is protected (translate_protect.py) and every chunk
       |         is structure-checked against its source before it is accepted
       |         -> data/translated/{id}.txt, data/translated/{id}_title.txt
       v
04_upload.py     Sanitize (sanitize.py), upload through the API with robust
                 login/token handling (wiki_api.py), read the page back and
                 render-check it (verify_render.py)
                 -> live pages on ltrc.sciwiki.in, data/upload_state.json
```

Helpers: `verify_render.py` (render any page/preview with SciWiki's parser and
report problems), `import_images.py` (find images SciWiki cannot show; import the
free ones), `05_fix_titles.py` (manual title fixes), `check_refs.py` (list broken
`<ref>` tags in a file).

Every stage is resumable: re-running a script skips work it already did
(existing files, or existing SciWiki pages) and only processes what's left.

## 1. Setup

```bash
cd IS
python3 -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

### Gemini API key

Get your own key from [Google AI Studio](https://aistudio.google.com/apikey)
— do not reuse anyone else's key. Then:

```bash
cp .env.example .env
```

Edit `.env` and set:

```
GEMINI_API_KEY=your-own-key-here
```

`.env` is git-ignored — never commit it, and never paste your key into
`config.py` or any other tracked file.

### SciWiki account

Use your existing SciWiki contributor account — do not share logins between
members. Put your username in `config.py`'s `SCIWIKI_USERNAME` (see the
table in the next section).

If someone on the team doesn't have an account yet, self-registration is
open at <https://ltrc.sciwiki.in/index.php/Special:CreateAccount> (username
+ password + a simple CAPTCHA).

**Never write your password anywhere in this project.** It is not stored
in `config.py`, `.env`, or any file — `04_upload.py` asks for it
interactively, only when it logs in (or `SCIWIKI_PASSWORD` is set in your
shell for an unattended run). It is held in memory only so the uploader can
log in again if the wiki drops the session, and is never printed or logged.

## 2. Configure `config.py`

Open `config.py` and set these for yourself:

| Setting | What it is | Example |
|---|---|---|
| `TOPIC` | A subtopic page from Wikipedia's ["List of lists of lists"](https://en.wikipedia.org/wiki/List_of_lists_of_lists) | `"Lists of astronomical objects"` |
| `TARGET_LANGUAGE` | Your regional language, in English | `"Hindi"`, `"Tamil"`, `"Telugu"` |
| `START_ID` / `END_ID` | Your assigned article ID range — see table below | `10001` / `15000` |
| `MAX_ARTICLES` | How many articles to fetch/translate/upload this run | `100` |
| `SCIWIKI_USERNAME` | Your SciWiki username | `"YourUsername"` |
| `ATTRIBUTION_TEMPLATE` | The 3-line attribution footer added to every page | translate once into your language |

`MAX_ARTICLES` must fit inside your `START_ID`–`END_ID` range — the scripts
will refuse to run otherwise.

The few phrases the sanitizer has to *generate* itself (e.g. "as of", the
MeSH/PDB link captions) live in `template_handlers.LABELS` and are Telugu;
change them if you translate into another language.


## 3. Run the pipeline

```bash
python 01_collect.py     # writes data/articles.csv
python 02_download.py    # writes data/raw/{id}.txt
python 03_translate.py   # writes data/translated/{id}.txt + {id}_title.txt
python -m unittest discover -s tests     # all offline tests must pass
python 04_upload.py --preview            # DRY RUN: sanitize + render-check, writes nothing
python 04_upload.py --live               # upload (asks for the SciWiki password)
```

Steps 1–3 are safe to re-run any time (they skip already-completed work).
**`04_upload.py` is a dry run unless you pass `--live`.**

### Uploading safely

```bash
python 04_upload.py                          # dry run: shows what would be created/updated
python 04_upload.py --preview                # + renders every page with SciWiki's parser and checks it
python 04_upload.py --live --ids 30801-30803 # try 2-3 articles first
python 04_upload.py --live                   # then the batch
python 04_upload.py --live --retry-failed    # only what failed last time
python 04_upload.py --live --update-existing # also replace our earlier uploads whose text differs
```

What it guarantees:

* An existing page is **never touched** unless you pass `--update-existing`
  (our own earlier upload that differs) or `--overwrite-foreign` (last edited by
  someone else). A page that already holds exactly the new text is skipped.
* New pages use `createonly`, so they can never overwrite a page created meanwhile.
* Two article IDs with the same SciWiki title are detected (the second is skipped).
* Login/CSRF problems are recovered automatically (see below), and a lost
  session in the middle of a batch no longer fails the remaining articles.
* After each save the page is read back and compared, then rendered and checked
  for Cite errors, bare `[n]` markers, red template/image links and leaked markup.
* Progress is written to `data/upload_state.json` after every article.

### If an upload fails with `badtoken: Invalid CSRF token`

The old uploader fetched one token at login and reused it for the whole batch.
When the wiki stopped honouring that session (expiry/eviction, lost cookie), every
later article failed. `wiki_api.py` now sends `assert=user`, refreshes the token
on `badtoken`, logs in again on `assertuserfailed`/anonymous token, sends the token
as the last field, uses timeouts, and retries network errors, HTTP 429/5xx, proxy
pages, `maxlag` and rate limits with back-off. Anything else (protected page,
abuse filter, CAPTCHA, blocked) is reported with its API error code and is *not*
retried blindly; fix the cause and run `--retry-failed`.

### Recovering a partly failed batch

```bash
python 04_upload.py --preview                 # which pages are new / identical / differ (read-only)
python 04_upload.py --live                    # creates ONLY the pages that do not exist yet
python 04_upload.py --live --update-existing  # (optional) replace earlier uploads that had sanitizer defects
python verify_render.py --live 30808 30865    # re-check specific live pages
```

Articles without a translation file are listed as "not processable"; run
`03_translate.py` for them first.

## What the sanitizer (`sanitize.py`) actually does

SciWiki (MediaWiki 1.43) has the Cite, ParserFunctions, Scribunto, Math and
InstantCommons features, but **none** of Wikipedia's templates or Lua modules
(only `Template:Infobox plant`). An unresolved `{{template}}` shows a red link
and loses its parameters, so `sanitize_for_sciwiki()` re-renders every template
as plain MediaWiki markup. It:

* parses templates like MediaWiki does: an unclosed `{{` is literal text (it used
  to swallow the rest of the article), `<nowiki>`/`<math>`/comments are opaque,
  every `<ref>` body is its own scope;
* converts all citation templates with `cite_format.py` (authors incl.
  `vauthors`, dates, title, journal/publisher/place/edition, volume/issue/pages,
  DOI/PMID/PMC/ISBN/ISSN/arXiv/bibcode links, URL, archive URL/date, access date;
  unknown parameters are appended, never dropped) and `{{sfn}}` into footnotes;
* converts `{{reflist|refs=...}}` (list-defined references) into
  `<references>...</references>` — previously the definitions ended up *outside*
  `<references />`, which rendered as a column of bare `[2] [3] [5]` markers;
* has handlers (`template_handlers.py`) for `isbn`, `sm`, `gene`, `meshname`,
  `anchor`, `refbegin/refend`, `pdb`, `pdbe-kb2`, `blockquote`, `columns-list`,
  `multiple image`, `gallery`, `biochem reaction subunit`, `as of`, `nuclide`,
  `GHS0x`, sister-project links, hlist/bulleted lists and 150+ more (173
  content handlers plus 119 intentional metadata drops);
* keeps every meaningful parameter of a template it does not know (it used to
  keep only the last positional value, or only the `<ref>`s) and drops
  parameter-less navboxes/maintenance tags *with a report entry*;
* repairs translation damage using the raw English text: translated namespaces
  (`[[వర్గం:..]]` → `[[Category:..]]`), rewritten/invented image file names, unclosed
  image links, dropped images, translated template names, a dropped `}}` on
  `{{reflist|refs=}}`;
* drops `{{#invoke:}}` Lua calls (they print "Script error" on SciWiki);
* repairs `<ref>` structure, adds a missing `<references />`, converts mhchem
  equations, normalizes headings.

`04_upload.py` prints, per article, what was repaired, which templates had no
handler (parameter text kept) and what was dropped. `sanitize_with_report()`
returns the same data programmatically.

## Images

SciWiki shows files from **Wikimedia Commons** through InstantCommons (verified:
462 of the 464 images of the current batch resolve), so `[[File:...]]` links are
kept. Files that exist **only on en.wikipedia** (local uploads, often fair use)
are not visible:

```bash
python import_images.py                # report (read-only)
python import_images.py --upload       # import the free-licensed ones (never non-free)
```

## Tests

```bash
python -m unittest discover -s tests   # offline; uses a fake MediaWiki for the uploader
python verify_render.py 30808          # render a sanitized article with SciWiki's own parser
```

## Known limitations

* **Images only on en.wikipedia that are non-free** (e.g. `Gabaergic Neurons.png`)
  cannot be copied; the link stays red. `.ogg` audio/video files show as a link
  (no media player extension on SciWiki).
* **Wikipedia navboxes, sidebars, hatnotes, `{{Spoken Wikipedia}}`, PDB galleries,
  interactive pathways, Lua-module output** live in Wikipedia's Template/Module
  namespaces and cannot be reproduced; they are dropped and listed in the report.
* **Citation-bundle templates** whose data lives inside the Wikipedia template
  (`{{NUBASE2020}}`, `{{Fricke1975}}`, `{{Merck13th}}`...) keep their arguments
  but not the hidden bibliography, except the handful copied into
  `template_handlers._BUNDLES`.
* `<ref group="lower-alpha">` footnotes show their group name until the wiki
  admins create the `MediaWiki:cite_link_label_group-*` messages.
* Link targets translated into Telugu point at pages that may not exist yet
  (red links) — a property of the translation, not the importer.
* Infobox citations are removed by `02_download.py` (`strip_refs`).
* Title extraction can occasionally fail on unusual infoboxes — fix it with a
  `MANUAL_TITLES` entry in `05_fix_titles.py`.
* `sani.py` is an old copy of the sanitizer kept for reference; it is not used.

## Troubleshooting

* **"CONFIG ERROR: MAX_ARTICLES exceeds your assigned ID range"** — lower
  `MAX_ARTICLES` or double check `START_ID`/`END_ID` against the team table.
* **"GEMINI_API_KEY is not set"** — create `.env` from `.env.example` and
  fill in your key.
* **An upload shows `ACTION : FAILED - <code>: <info>`** — the code is the MediaWiki
  API error (e.g. `protectedpage`, `abusefilter-disallowed`, `captcha`). Paste it
  when asking for help.
* **`RENDER CHECK:` lines after an upload** — the page was saved but the rendered
  page has a problem (Cite error, red template/image, ...). Fix the cause and re-run
  with `--update-existing`.
