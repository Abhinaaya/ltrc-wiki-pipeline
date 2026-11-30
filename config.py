"""
config.py

Central configuration for the Wikipedia -> regional-language SciWiki
translation pipeline. Edit the values below before running the pipeline:

    01_collect.py -> 02_download.py -> 03_translate.py -> 04_upload.py

Secrets (Gemini API key, SciWiki password) are NOT set in this file.
The Gemini key is read from a ".env" file (see .env.example) or an
environment variable; the SciWiki password is typed interactively by
04_upload.py (or taken from the SCIWIKI_PASSWORD environment variable of
that shell session for an unattended run) and is never stored in any file.
"""

import os
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent


# ============================================================
# 1. TOPIC
# ============================================================

TOPIC = "List_of_biomolecules"


# ============================================================
# 2. TARGET LANGUAGE
# ============================================================

TARGET_LANGUAGE = "Telugu"


# ============================================================
# 3. ARTICLE ID RANGE
# ============================================================

START_ID = 31201
END_ID = 31300  # inclusive

# 30173-30273 = 101 IDs
MAX_ARTICLES = 100


# ============================================================
# 4. SCIWIKI
# ============================================================

SCIWIKI_API_URL = "https://ltrc.sciwiki.in/api.php"
SCIWIKI_USERNAME = "Abhinaya"


# ============================================================
# 5. ATTRIBUTION TEMPLATE
# ============================================================

ATTRIBUTION_TEMPLATE = """----
''మూలం:'' ఇంగ్లీష్ వికీపీడియాలోని “{english_title}” వ్యాసానికి అనువాదం.
''మూల వ్యాసం:'' {english_title_url}
''ఈ అనువాదం స్వయంచాలకంగా రూపొందించబడింది.''"""


# ============================================================
# 6. GEMINI MODEL
# ============================================================

GEMINI_MODEL_NAME = "gemini-3.1-flash-lite"


# ============================================================
# PATHS (no need to change)
# ============================================================

DATA_DIR = BASE_DIR / "data"
ARTICLES_CSV = DATA_DIR / "articles.csv"
RAW_DIR = DATA_DIR / "raw"
TRANSLATED_DIR = DATA_DIR / "translated"


# ============================================================
# SECRETS -- loaded from .env, never hardcoded here
# ============================================================

def _load_dotenv(path):
    if not path.exists():
        return

    for line in path.read_text(
        encoding="utf-8"
    ).splitlines():

        line = line.strip()

        if (
            not line
            or line.startswith("#")
            or "=" not in line
        ):
            continue

        key, _, value = line.partition("=")

        os.environ.setdefault(
            key.strip(),
            value.strip().strip('"').strip("'")
        )


_load_dotenv(BASE_DIR / ".env")

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")


# ============================================================
# VALIDATION
# ============================================================

def validate():
    errors = []

    if END_ID < START_ID:
        errors.append(
            "END_ID must be >= START_ID."
        )

    range_size = END_ID - START_ID + 1

    if MAX_ARTICLES > range_size:
        errors.append(
            f"MAX_ARTICLES ({MAX_ARTICLES}) exceeds "
            f"your assigned ID range size ({range_size}). "
            f"Lower MAX_ARTICLES or check your "
            f"START_ID/END_ID against the team table "
            f"in README.md."
        )

    if not TOPIC.strip():
        errors.append(
            "TOPIC is empty."
        )

    if not TARGET_LANGUAGE.strip():
        errors.append(
            "TARGET_LANGUAGE is empty."
        )

    return errors