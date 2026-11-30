"""
regen_sanitized.py -- regenerate data/sanitized/<id>.txt directly from
data/translated/<id>.txt (using data/raw/<id>.txt only as the fallback
source for <ref> recovery), bypassing 04_upload.py and any other script
entirely. Use this to confirm sanitize.py itself produces correct output,
independent of whatever writes data/sanitized normally.

Usage (from the project root, same folder as sanitize.py):
    python regen_sanitized.py 30099
    python regen_sanitized.py 30096 30097 30098 30099
"""

import sys
from pathlib import Path

from sanitize import sanitize_for_sciwiki

TRANSLATED_DIR = Path("data/translated")
RAW_DIR = Path("data/raw")
OUT_DIR = Path("data/sanitized")


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)

    OUT_DIR.mkdir(parents=True, exist_ok=True)

    for article_id in sys.argv[1:]:
        translated_file = TRANSLATED_DIR / f"{article_id}.txt"
        raw_file = RAW_DIR / f"{article_id}.txt"

        if not translated_file.exists():
            print(f"[{article_id}] SKIP: {translated_file} not found")
            continue

        translated_text = translated_file.read_text(encoding="utf-8")
        raw_text = raw_file.read_text(encoding="utf-8") if raw_file.exists() else None

        out = sanitize_for_sciwiki(translated_text, raw_text=raw_text)

        out_file = OUT_DIR / f"{article_id}.txt"
        out_file.write_text(out, encoding="utf-8")

        chem_leftovers = out.count("<chem") + out.count("<ce>") + out.count("<math")
        ref_word_leftovers = out.count(".ref ") + out.count(".ref\n")

        print(
            f"[{article_id}] wrote {len(out):,} chars -> {out_file}  "
            f"(chem-tag leftovers: {chem_leftovers}, '.ref' leftovers: {ref_word_leftovers})"
        )


if __name__ == "__main__":
    main()