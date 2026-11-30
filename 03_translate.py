import re
import sys
import time
import random
from pathlib import Path

import pandas as pd
from google import genai
from google.genai import types

import config


# ============================================================
# CONFIG
# ============================================================

if not config.GEMINI_API_KEY:
    print("ERROR: GEMINI_API_KEY is not set.")
    print("Create a .env file (see .env.example) with your own key, or")
    print("export GEMINI_API_KEY=... before running this script.")
    sys.exit(1)

TARGET_LANGUAGE = config.TARGET_LANGUAGE
MODEL_NAME = config.GEMINI_MODEL_NAME

MAX_CHARS = 30000            # try 15000 if failures continue
MAX_RETRIES = 8              # per API call (with exponential backoff)
DELAY_BETWEEN_CHUNKS = 1
FINAL_RETRY_ROUNDS = 3       # extra passes over failed articles at the end
COOLDOWN_BETWEEN_ROUNDS = 60 # seconds to wait before each extra pass
PROTECT_RETRIES = 3          # re-ask Gemini if protected markup comes back damaged

# Keep <ref>...</ref> citations out of Gemini entirely (they stay in English,
# exactly as on Wikipedia, and can never be corrupted). Set False to translate them.
PROTECT_REFS = True

RETRYABLE_CODES = {429, 500, 503, 504}

# Primary model first, then fallbacks (must be models available to your key).
# The model switches to the next one after every 3 failed attempts.
_fallbacks = ["gemini-2.5-flash", "gemini-2.5-flash-lite"]
MODEL_CHAIN = [MODEL_NAME] + [m for m in _fallbacks if m != MODEL_NAME]

BASE_DIR = Path(__file__).resolve().parent

CSV_FILE = config.ARTICLES_CSV
RAW_DIR = config.RAW_DIR
TRANSLATED_DIR = config.TRANSLATED_DIR

TRANSLATED_DIR.mkdir(parents=True, exist_ok=True)

client = genai.Client(api_key=config.GEMINI_API_KEY)

# Table cells with exactly these contents are never translated
KEEP_AS_IS = {
    "chembl", "chemspider", "kegg", "unii", "inchi", "smiles", "key",
    "jsmol", "pubchem", "drugbank", "chebi", "mesh",
}
def get_limit():
    if "--limit" in sys.argv:
        return int(sys.argv[sys.argv.index("--limit") + 1])
    return None

LIMIT = get_limit()


# ============================================================
# PROTECTED MARKUP (chemical equations, maths, references)
# ============================================================
#
# Gemini sometimes drops or rewrites <chem>/<math> tags, which is how
#   <chem>Fd_{ox}^{0} + e- <-> Fd_{red}-</chem>
# ended up as plain text on the wiki. So before translating, every such
# piece is replaced by a token like @@K0@@ and put back afterwards.

#
# The protection / restoration / validation code lives in translate_protect.py
# (pure Python, unit-tested without an API key). It also protects whole image
# links, "[[Category:" prefixes, bare {{templates}} and gallery lines, and
# validate() checks that the structure of a translated chunk still matches its
# source (a damaged chunk is retried).

import translate_protect  # noqa: E402
from translate_protect import reinsert_missing, restore, validate  # noqa: E402


def protect(text):
    return translate_protect.protect(text, protect_refs=PROTECT_REFS)


# ============================================================
# TRANSLATION PROMPTS
# ============================================================

SYSTEM_PROMPT = f"""
You are a professional {TARGET_LANGUAGE} scientific translator.

Translate ONLY the provided Wikipedia article text into natural,
professional {TARGET_LANGUAGE}.

Rules:

1. Do NOT summarize.
2. Do NOT shorten the content.
3. Do NOT add new information.
4. Preserve all names, numbers, dates, equations and scientific facts.
5. Preserve scientific terminology accurately.
6. Keep important scientific acronyms such as NASA, HST, ESA, etc.
7. Preserve headings and paragraph structure as much as possible.
8. Preserve Wikipedia markup, templates, references, links and formatting.
9. Do not write an introduction or conclusion.
10. Output ONLY the {TARGET_LANGUAGE} translation.
11. Do not mention that the text is a chunk.
12. Do not repeat content from previous chunks.
13. Never translate or alter chemical identifiers, InChI/SMILES strings,
    CAS numbers, URLs, file names, HTML tags or anything inside <code>...</code>.
14. Tokens that look like @@K0@@, @@K1@@, @@K2@@ ... stand for protected
    markup (equations, formulas, references). Copy EVERY such token into
    the translation exactly once, exactly as written, at the matching
    position. Never translate, change, renumber, merge or delete them.
"""


FIRST_CHUNK_PROMPT = f"""
You are translating a Wikipedia scientific article into {TARGET_LANGUAGE}.

In addition to translating the article, identify the MAIN ARTICLE TITLE.

The title must be the actual title of the article, NOT:
- a section heading
- a subsection heading
- a caption
- a person's name appearing inside the article
- a random bold phrase
- an infobox field that is not the article title
- an HTML comment (text between <!-- and -->)

Return the result EXACTLY in this format:

TITLE:
<{TARGET_LANGUAGE} article title>

ARTICLE:
<{TARGET_LANGUAGE} translated article>

Rules for the title:

1. Translate the English article title naturally into {TARGET_LANGUAGE}.
2. Preserve proper names, scientific names, abbreviations and catalogue names where appropriate.
3. For astronomical catalogue/object names, preserve the scientific identifier.
4. Do not include explanations in the title.
5. Do not put quotation marks around the title.

Rules for the article:

- Translate the complete provided text.
- Do NOT summarize.
- Do NOT shorten.
- Do NOT add information.
- Preserve numbers, names, dates, equations and scientific facts.
- Preserve Wikipedia markup, templates, references, links and formatting.
- Never translate or alter chemical identifiers, InChI/SMILES strings,
  CAS numbers, URLs, file names, HTML tags or anything inside <code>...</code>.
- Tokens that look like @@K0@@, @@K1@@, @@K2@@ ... stand for protected
  markup (equations, formulas, references). Copy EVERY such token into the
  article exactly once, exactly as written, at the matching position. Never
  translate, change, renumber, merge or delete them.
- Output only the requested TITLE and ARTICLE sections.
"""


TABLE_PROMPT = f"""
You are a professional {TARGET_LANGUAGE} scientific translator.

Below is a numbered list of short labels and values taken from the infobox
(chemical data table) of a Wikipedia article. Translate each item into
{TARGET_LANGUAGE}.

Rules:

1. Keep numbers, units, chemical formulas, CAS numbers, identifiers and
   database names (ChEMBL, ChemSpider, KEGG, PubChem, UNII, etc.) exactly as they are.
2. Keep proper names and scientific acronyms in English where that is the usual practice.
   Do NOT add the English original in brackets after the translation.
3. Keep HTML tags such as <br />, <sub>...</sub> and <sup>...</sup> unchanged
   (for example Fe<sub>2</sub>S<sub>2</sub> must stay exactly like that).
4. Do NOT add explanations and do NOT merge or skip items.
5. Output EXACTLY one line per item, in this format:

[[1]] translation of item 1
[[2]] translation of item 2

ITEMS:
"""


# ============================================================
# API CALL WITH EXPONENTIAL BACKOFF + MODEL FALLBACK
# ============================================================

def generate_with_retry(prompt):
    """Call Gemini with exponential backoff, jitter and model fallback.
    Returns the response text, or None if every attempt fails."""

    for attempt in range(1, MAX_RETRIES + 1):

        # Switch to the next fallback model after every 3 failures
        model = MODEL_CHAIN[min((attempt - 1) // 3, len(MODEL_CHAIN) - 1)]

        try:
            response = client.models.generate_content(
                model=model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    temperature=0.2,
                    automatic_function_calling=types.AutomaticFunctionCallingConfig(
                        disable=True
                    ),
                ),
            )

            if response.text and response.text.strip():
                return response.text

            print("Empty response received.")

        except Exception as e:
            code = getattr(e, "code", None)

            print(
                f"Attempt {attempt}/{MAX_RETRIES} failed on {model}: "
                f"{code or ''} {str(e)[:150]}"
            )

            # Don't retry errors that can never succeed (bad key, bad request)
            if code is not None and code not in RETRYABLE_CODES:
                return None

        if attempt < MAX_RETRIES:
            wait = min(2 ** attempt * 5, 120) + random.uniform(0, 5)
            print(f"Retrying in {wait:.0f} seconds...")
            time.sleep(wait)

    return None


# ============================================================
# INFOBOX TABLE HANDLING
# ============================================================

# Matches table lines like:
#   "! label"
#   "| value"
#   '! colspan="2" style="background:#f5e9b8; text-align:center" | Names'
#   '! style="text-align:left; width:40%" | CAS Number'
# Group 1 = markup prefix (kept as is), group 2 = the text content.
CELL_RE = re.compile(r'^((?:!|\|) (?:(?:[a-z]+="[^"]*"\s*)+\| )?)(.*)$')


def split_leading_table(text):
    """Split a leading {| ... |} table off the article.
    Returns (table, rest). table is "" if there is none."""

    stripped = text.lstrip()

    if not stripped.startswith("{|"):
        return "", text

    end = stripped.find("\n|}")
    if end == -1:
        return "", text

    end += 3
    return stripped[:end], stripped[end:].lstrip("\n")


def is_translatable(content):
    """True only for cells that contain real words (not IDs/codes/numbers)."""

    content = content.strip()

    if not content:
        return False
    if "<code" in content or "[[" in content or "style=" in content:
        return False                      # codes, image rows, attributes
    if "[http" in content:
        return False                      # external-link cells (Pfam, InterPro...)
    if not re.search(r"[A-Za-z]", content):
        return False                      # pure numbers / symbols
    if content.lower() in KEEP_AS_IS:
        return False
    if " " not in content and re.search(r"[\d=()\[\]/#@+\\]", content):
        return False                      # CCl2F2, ChEMBL2106634, SMILES, etc.

    return True


def remove_english_in_brackets(translated, original):
    """Remove '(original English)' if the model added it after the translation."""

    cleaned = translated.replace(f"({original})", "").replace(f"（{original}）", "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned or translated


def translate_cells(contents):
    """Translate a list of short strings in ONE call.
    Returns a list of translations (same length); falls back to the
    original text for any item that couldn't be parsed."""

    numbered = "\n".join(f"[[{i}]] {c}" for i, c in enumerate(contents, start=1))
    prompt = TABLE_PROMPT + numbered

    for _ in range(2):
        result = generate_with_retry(prompt)
        if not result:
            continue

        found = re.findall(
            r"\[\[(\d+)\]\]\s*(.*?)(?=\n\s*\[\[\d+\]\]|\Z)", result, re.S
        )
        mapping = {}
        for num, value in found:
            value = re.sub(r"\s+", " ", value).strip()
            if value:
                mapping[int(num)] = value.replace("|", "&#124;")

        # Accept if most items came back
        if len(mapping) >= max(1, int(len(contents) * 0.8)):
            return [
                remove_english_in_brackets(mapping.get(i, contents[i - 1]), contents[i - 1])
                for i in range(1, len(contents) + 1)
            ]

        print("Table translation response incomplete, retrying...")

    return None


def translate_table(table):
    """Translate only the text cells of the table; rebuild markup in Python."""

    lines = table.split("\n")
    targets = []   # (line_index, prefix, content)

    for idx, line in enumerate(lines):
        m = CELL_RE.match(line)
        if m and is_translatable(m.group(2)):
            targets.append((idx, m.group(1), m.group(2).strip()))

    if not targets:
        return table

    translations = translate_cells([t[2] for t in targets])
    if translations is None:
        return None

    for (idx, prefix, _), translated in zip(targets, translations):
        lines[idx] = f"{prefix}{translated}"

    return "\n".join(lines)


# ============================================================
# SPLIT ARTICLE INTO PARAGRAPH-AWARE CHUNKS
# ============================================================

def split_into_chunks(text, max_chars=MAX_CHARS):

    paragraphs = text.split("\n\n")

    chunks = []
    current = ""

    for paragraph in paragraphs:

        # Very large paragraph
        if len(paragraph) > max_chars:

            if current:
                chunks.append(current)
                current = ""

            start = 0

            while start < len(paragraph):
                end = start + max_chars
                chunks.append(paragraph[start:end])
                start = end

            continue

        # Add paragraph to current chunk
        if len(current) + len(paragraph) + 2 <= max_chars:

            if current:
                current += "\n\n" + paragraph
            else:
                current = paragraph

        else:

            if current:
                chunks.append(current)

            current = paragraph

    if current:
        chunks.append(current)

    return chunks


# ============================================================
# CLEAN TITLE
# ============================================================

def clean_title(title):

    if not title:
        return ""

    title = title.strip()

    # Remove accidental markdown/wikilink formatting
    title = title.replace("'''", "")
    title = title.replace("''", "")

    # [[English|Translated]]
    if "[[" in title and "]]" in title:

        match = re.search(r"\[\[[^|\]]+\|([^\]]+)\]\]", title)

        if match:
            title = match.group(1)

    # [[Translated]]
    title = title.replace("[[", "")
    title = title.replace("]]", "")

    # Remove accidental quotation marks
    title = title.strip("\"'“”‘’ ")

    return title.strip()


# ============================================================
# PARSE FIRST CHUNK RESPONSE
# ============================================================

def parse_first_chunk_response(response_text):

    if not response_text:
        return None, None

    text = response_text.strip()

    title_marker = "TITLE:"
    article_marker = "ARTICLE:"

    title_pos = text.find(title_marker)
    article_pos = text.find(article_marker)

    if title_pos == -1 or article_pos == -1:
        print("Could not find TITLE/ARTICLE sections.")
        return None, None

    title = text[title_pos + len(title_marker):article_pos].strip()
    article = text[article_pos + len(article_marker):].strip()

    title = clean_title(title)

    if not title:
        print("Empty title received.")
        return None, None

    if not article:
        print("Empty translated article received.")
        return None, None

    return title, article


# After PROTECT_RETRIES attempts the chunk may still fail the structure check.
# True  = keep the best attempt and write its problems next to the chunk
#         (sanitize.py repairs images, categories and template names from the
#         raw text, and 04_upload.py reports what it repaired);
# False = treat the chunk as failed (the article is retried on the next run).
ACCEPT_BEST_AFTER_RETRIES = True


def _accept_best(best, chunk_number):
    """best = (n_problems, title, article, problems) or None.
    Returns (title, article) for the first chunk / (None, article, ..) shape
    used by translate_chunk, or (None, None) when nothing is acceptable."""

    if best is None:
        return None, None

    n, title, article, problems = best

    if not ACCEPT_BEST_AFTER_RETRIES:
        return None, None

    print(
        f"WARNING: chunk {chunk_number} still has {n} structure problem(s) "
        f"after {PROTECT_RETRIES} attempts; keeping the best attempt: {problems[:5]}"
    )
    STRUCTURE_WARNINGS.append((chunk_number, problems))

    return title, article


STRUCTURE_WARNINGS = []


# ============================================================
# TRANSLATE FIRST CHUNK
# ============================================================

def _restore_with_repair(protected, model_output, store):
    """restore() the protected pieces; if the model dropped some, put them back at
    their position (translate_protect.reinsert_missing) instead of failing."""
    text, missing = restore(model_output, store)
    if missing:
        repaired = reinsert_missing(protected, model_output, missing)
        text2, missing2 = restore(repaired, store)
        if not missing2:
            print(f"Gemini dropped {len(missing)} protected piece(s) {missing[:10]} "
                  f"- re-inserted them at their source position.")
            return text2, []
    return text, missing


def translate_first_chunk(text, chunk_number, total_chunks, english_title):

    protected, store = protect(text)

    if store:
        print(f"Protected {len(store)} markup pieces (chem/math/refs).")

    prompt = FIRST_CHUNK_PROMPT + f"""

The original English article title is:

{english_title}

This is chunk {chunk_number} of {total_chunks}.

Do not mention the chunk number in your output.

ARTICLE TEXT:
{protected}
"""

    # Also retry if the TITLE/ARTICLE format comes back malformed,
    # if Gemini damaged any protected markup, or if the markup structure of the
    # translation no longer matches the source (see translate_protect.validate)
    best = None  # (number_of_problems, title, article)

    for _ in range(PROTECT_RETRIES):

        result = generate_with_retry(prompt)

        if result:
            title, article = parse_first_chunk_response(result)

            if title and article:
                article, missing = _restore_with_repair(protected, article, store)

                if missing:
                    print(
                        f"Gemini dropped {len(missing)} protected piece(s) "
                        f"{missing[:10]} - retrying..."
                    )
                    continue

                problems = validate(text, article)

                if not problems:
                    return title, article

                print(f"Structure check failed ({len(problems)}): {problems[:3]} - retrying...")

                if best is None or len(problems) < best[0]:
                    best = (len(problems), title, article, problems)
                continue

            print("Could not parse Gemini response.")

    return _accept_best(best, chunk_number)


# ============================================================
# TRANSLATE NORMAL CHUNK
# ============================================================

def translate_chunk(text, chunk_number, total_chunks):

    protected, store = protect(text)

    if store:
        print(f"Protected {len(store)} markup pieces (chem/math/refs).")

    prompt = SYSTEM_PROMPT + f"""

Translate the following article text.

This is chunk {chunk_number} of {total_chunks}.

Do not mention the chunk number in your output.

ARTICLE TEXT:
{protected}
"""

    best = None

    for _ in range(PROTECT_RETRIES):

        result = generate_with_retry(prompt)

        if not result:
            continue

        translated, missing = _restore_with_repair(protected, result.strip(), store)

        if missing:
            print(
                f"Gemini dropped {len(missing)} protected piece(s) "
                f"{missing[:10]} - retrying..."
            )
            continue

        problems = validate(text, translated)

        if not problems:
            return translated

        print(f"Structure check failed ({len(problems)}): {problems[:3]} - retrying...")

        if best is None or len(problems) < best[0]:
            best = (len(problems), None, translated, problems)

    return _accept_best(best, chunk_number)[1]


# ============================================================
# FALLBACK: a chunk that keeps failing is translated in smaller pieces
# ============================================================
#
# The longer the text (and the more protected markup pieces it holds), the more
# likely the model damages something. If a whole chunk still fails after the
# retries and the re-insertion of dropped pieces, it is cut into pieces of
# SPLIT_FALLBACK_CHARS and each piece is translated on its own.

SPLIT_FALLBACK_CHARS = 8000


def translate_in_pieces(chunk, chunk_number, total_chunks, english_title):
    """-> (title or None, translated or None). english_title=None: a normal chunk."""

    pieces = split_into_chunks(chunk, SPLIT_FALLBACK_CHARS)

    if len(pieces) < 2:
        return None, None

    print(f"Retrying chunk {chunk_number} in {len(pieces)} smaller pieces...")

    title = None
    out = []

    for n, piece in enumerate(pieces, start=1):

        if n == 1 and english_title is not None:
            title, part = translate_first_chunk(piece, chunk_number, total_chunks, english_title)
            if title is None or part is None:
                return None, None
        else:
            part = translate_chunk(piece, chunk_number, total_chunks)
            if part is None:
                print(f"Piece {n}/{len(pieces)} failed.")
                return None, None

        out.append(part)
        time.sleep(DELAY_BETWEEN_CHUNKS)

    return title, "\n\n".join(out)


# ============================================================
# SAVE TITLE
# ============================================================

def save_translated_title(article_id, translated_title):

    title_file = TRANSLATED_DIR / f"{article_id}_title.txt"

    title_file.write_text(translated_title, encoding="utf-8")

    print(f"Title saved: {translated_title}")


# ============================================================
# TRANSLATE ONE ARTICLE
# ============================================================

def translate_article(article_id, english_title):

    raw_file = RAW_DIR / f"{article_id}.txt"

    article_dir = TRANSLATED_DIR / f"{article_id}_chunks"
    article_dir.mkdir(parents=True, exist_ok=True)

    final_file = TRANSLATED_DIR / f"{article_id}.txt"
    title_file = TRANSLATED_DIR / f"{article_id}_title.txt"
    table_file = article_dir / "table.txt"

    # Already completely translated
    if final_file.exists() and title_file.exists():
        print(f"\n[{article_id}] Already translated. Skipping...")
        return True

    # Check raw article
    if not raw_file.exists():
        print(f"\n[{article_id}] RAW FILE NOT FOUND")
        return False

    text = raw_file.read_text(encoding="utf-8")

    if not text.strip():
        print(f"\n[{article_id}] Empty article")
        return False

    print("\n" + "=" * 70)
    print(f"Article ID : {article_id}")
    print(f"English    : {english_title}")
    print(f"Length     : {len(text):,} characters")

    # --------------------------------------------------------
    # Split off the infobox table and translate it separately
    # --------------------------------------------------------

    table, body = split_leading_table(text)
    translated_table = ""

    if table:
        if table_file.exists():
            print("Infobox table already translated.")
            translated_table = table_file.read_text(encoding="utf-8")
        else:
            print("Translating infobox table...")
            translated_table = translate_table(table)

            if translated_table is None:
                print(f"FAILED: Article {article_id}, infobox table")
                return False

            table_file.write_text(translated_table, encoding="utf-8")
            print("Saved: table.txt")

            time.sleep(DELAY_BETWEEN_CHUNKS)

    if not body.strip():
        print(f"\n[{article_id}] Article body is empty after removing the table")
        return False

    # Split article body
    chunks = split_into_chunks(body)
    total_chunks = len(chunks)

    print(f"Chunks     : {total_chunks}")

    translated_chunks = []
    translated_title = None

    for i, chunk in enumerate(chunks, start=1):

        chunk_file = article_dir / f"{i:04d}.txt"

        # ====================================================
        # FIRST CHUNK
        # ====================================================

        if i == 1:

            # Existing first chunk
            if chunk_file.exists():

                print(f"[{i}/{total_chunks}] First chunk already exists.")

                translated = chunk_file.read_text(encoding="utf-8")

                # Recover title from separate file
                if title_file.exists():
                    translated_title = title_file.read_text(
                        encoding="utf-8"
                    ).strip()

                else:
                    print("WARNING: First chunk exists but title file is missing.")
                    print("Re-translating first chunk to generate title.")
                    chunk_file.unlink()

                if translated_title and translated:
                    translated_chunks.append(translated)
                    continue

            # Translate first chunk
            print(f"[{i}/{total_chunks}] Translating + extracting title...")
            print(f"Chunk size: {len(chunk):,} characters")

            translated_title, translated = translate_first_chunk(
                chunk, i, total_chunks, english_title
            )

            if translated_title is None or translated is None:
                translated_title, translated = translate_in_pieces(
                    chunk, i, total_chunks, english_title
                )

            if translated_title is None or translated is None:
                print(f"FAILED: Article {article_id}, chunk {i}")
                return False

            chunk_file.write_text(translated, encoding="utf-8")
            save_translated_title(article_id, translated_title)

            print(f"Saved: {chunk_file.name}")

            translated_chunks.append(translated)
            time.sleep(DELAY_BETWEEN_CHUNKS)
            continue

        # ====================================================
        # NORMAL CHUNKS
        # ====================================================

        if chunk_file.exists():

            print(f"[{i}/{total_chunks}] Already translated. Skipping...")

            translated_chunks.append(chunk_file.read_text(encoding="utf-8"))
            continue

        print(f"[{i}/{total_chunks}] Translating...")
        print(f"Chunk size: {len(chunk):,} characters")

        translated = translate_chunk(chunk, i, total_chunks)

        if translated is None:
            _, translated = translate_in_pieces(chunk, i, total_chunks, None)

        if translated is None:
            print(f"FAILED: Article {article_id}, chunk {i}")
            return False

        # Save immediately so progress is never lost
        chunk_file.write_text(translated, encoding="utf-8")

        print(f"Saved: {chunk_file.name}")

        translated_chunks.append(translated)
        time.sleep(DELAY_BETWEEN_CHUNKS)

    # Make sure title exists
    if not translated_title:

        if title_file.exists():
            translated_title = title_file.read_text(encoding="utf-8").strip()

        else:
            print("ERROR: Title was not generated.")
            return False

    # Combine: table first, then the translated body
    parts = []
    if translated_table:
        parts.append(translated_table)
    parts.extend(translated_chunks)

    final_text = "\n\n".join(parts)

    final_file.write_text(final_text, encoding="utf-8")

    print(f"\nCOMPLETED: {article_id}")
    print(f"Title: {translated_title}")
    print(f"Article saved: {final_file}")

    return True


# ============================================================
# MAIN
# ============================================================

def main():

    print("=" * 70)
    print(f"{TARGET_LANGUAGE.upper()} WIKIPEDIA TRANSLATION")
    print("=" * 70)
    print(f"Model chain: {' -> '.join(MODEL_CHAIN)}")

    df = pd.read_csv(CSV_FILE)
    if LIMIT:
        df = df.head(LIMIT)
        print(f"--limit {LIMIT}: only translating the first {LIMIT} articles")

    print(f"Total articles found: {len(df)}")

    success = 0
    failed_articles = []

    # --------------------------------------------------------
    # Main pass
    # --------------------------------------------------------

    for index, row in df.iterrows():

        article_id = int(row["article_id"])
        english_title = str(row["english_title"])

        print(f"\n\nPROCESSING {index + 1}/{len(df)}")

        try:

            if translate_article(article_id, english_title):
                success += 1
            else:
                failed_articles.append((article_id, english_title))

        except KeyboardInterrupt:

            print("\n\nStopped by user.")
            print("You can run the script again to resume.")
            break

        except Exception as e:

            print(f"\nERROR processing {article_id}:")
            print(e)

            failed_articles.append((article_id, english_title))

    # --------------------------------------------------------
    # Extra passes over failed articles
    # (finished chunks are skipped, only missing ones are retried)
    # --------------------------------------------------------

    try:

        for round_num in range(1, FINAL_RETRY_ROUNDS + 1):

            if not failed_articles:
                break

            print("\n" + "=" * 70)
            print(
                f"RETRY ROUND {round_num}/{FINAL_RETRY_ROUNDS}: "
                f"{len(failed_articles)} failed articles"
            )
            print("=" * 70)

            print(f"Cooling down for {COOLDOWN_BETWEEN_ROUNDS} seconds...")
            time.sleep(COOLDOWN_BETWEEN_ROUNDS)

            still_failed = []

            for article_id, english_title in failed_articles:

                try:

                    if translate_article(article_id, english_title):
                        success += 1
                    else:
                        still_failed.append((article_id, english_title))

                except Exception as e:

                    print(f"\nERROR processing {article_id}:")
                    print(e)

                    still_failed.append((article_id, english_title))

            failed_articles = still_failed

    except KeyboardInterrupt:

        print("\n\nStopped by user.")
        print("You can run the script again to resume.")

    # --------------------------------------------------------
    # Final summary
    # --------------------------------------------------------

    print("\n")
    print("=" * 70)
    print("TRANSLATION FINISHED")
    print("=" * 70)

    print(f"Successful : {success}")
    print(f"Failed     : {len(failed_articles)}")

    if failed_articles:
        print("Still failed (re-run the script to resume):")

        for article_id, english_title in failed_articles:
            print(f"  - {article_id}: {english_title}")

    print(f"Output     : {TRANSLATED_DIR}")
    print("=" * 70)


# ============================================================
# RUN
# ============================================================

if __name__ == "__main__":
    main()