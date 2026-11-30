r"""
check_refs.py -- list broken <ref> tags in one or more text files.

Usage (PowerShell):
    python check_refs.py data\raw\30098.txt data\translated\30098.txt data\sanitized\30098.txt

Run it on the RAW, TRANSLATED and sanitized file of the same article.
  * problem already in RAW        -> comes from Wikipedia/scraper
  * problem appears in TRANSLATED -> Gemini broke it
  * problem still in sanitized    -> sanitizer needs another rule

Note: uses a STACK to match <ref>/</ref>, so a <ref> nested inside another
<ref> (a footnote that itself cites a source) is handled correctly instead
of being reported as broken.
"""

import re
import sys
from pathlib import Path

TOKEN = re.compile(r"<\s*(/?)\s*ref\b([^<>]*?)(/?)\s*>", re.I)
EMPTY = re.compile(r"<ref\b(?![^<>]*\bname\s*=)[^<>]*(?<!/)>\s*</ref\s*>", re.I)
UNNAMED_SELF = re.compile(r"<ref\b(?![^<>]*\bname\s*=)[^<>]*/\s*>", re.I)
NAME = re.compile(r"""name\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'/>]+))""", re.I)


def line_of(text, pos):
    return text.count("\n", 0, pos) + 1


def ctx(text, pos):
    return text[max(0, pos - 70): pos + 90].replace("\n", " / ")


def name_of(attrs):
    m = NAME.search(attrs)
    return (m.group(1) or m.group(2) or m.group(3)) if m else None


def check(path):
    text = Path(path).read_text(encoding="utf-8")
    print("=" * 70)
    print(path)
    print("=" * 70)
    problems = 0

    for m in EMPTY.finditer(text):
        problems += 1
        print(f"[EMPTY unnamed ref]     line {line_of(text, m.start())}: {ctx(text, m.start())}")
    for m in UNNAMED_SELF.finditer(text):
        problems += 1
        print(f"[UNNAMED self-closing]  line {line_of(text, m.start())}: {ctx(text, m.start())}")

    # Stack-based matching so a <ref> nested inside another <ref> (valid
    # MediaWiki: a footnote that cites its own source) is not misreported.
    stack = []
    defined, used, empty_named = set(), [], []
    open_start_for_name = {}

    for tok in TOKEN.finditer(text):
        is_close = tok.group(1) == "/"
        is_self = tok.group(3) == "/" and not is_close
        if is_self:
            n = name_of(tok.group(2))
            if n:
                used.append((n, tok.start()))
            continue
        if is_close:
            if not stack:
                problems += 1
                print(f"[STRAY </ref>]          line {line_of(text, tok.start())}: {ctx(text, tok.start())}")
            else:
                open_tok, content_start = stack.pop()
                n = name_of(open_tok.group(2))
                if n:
                    body = text[content_start:tok.start()]
                    if body.strip():
                        defined.add(n)
                    else:
                        empty_named.append((n, open_tok.start()))
        else:
            stack.append((tok, tok.end()))

    for open_tok, _ in stack:
        problems += 1
        print(f"[UNCLOSED <ref>]        line {line_of(text, open_tok.start())}: {ctx(text, open_tok.start())}")

    for n, pos in empty_named:
        if n not in defined:  # a sibling with content elsewhere still counts as defined
            problems += 1
            print(f"[EMPTY named '{n}']    line {line_of(text, pos)}: {ctx(text, pos)}")

    for n, pos in used:
        if n not in defined:
            problems += 1
            print(f"[UNDEFINED name '{n}']  line {line_of(text, pos)}: {ctx(text, pos)}")

    print(f"\n{problems} problem(s) found\n")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    for p in sys.argv[1:]:
        check(p)