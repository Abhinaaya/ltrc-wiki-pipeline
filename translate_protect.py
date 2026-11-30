"""
translate_protect.py

Markup protection and structural validation for the Gemini translation step
(03_translate.py). Pure standard library, so it is unit-tested without an API
key.

Problems this module fixes (seen in the real batch):

  * Image links: only the prefix of "[[File:X.png|right|thumb|upright=1.30|caption]]"
    used to be protected, and the closing "]]" was left to the model. Gemini
    sometimes moved the protected prefix into the middle of a paragraph and
    invented a new, complete image link (with a different file name) for the
    caption. That left an UNCLOSED "[[File:" which swallowed the following text
    into an image caption, and made 5 pictures in one article unrenderable.
    Now the prefix AND the closing "]]" are tokens around the caption, so the
    caption is the only thing the model can touch.
  * "[[Category:X]]" came back as "[[వర్గం:X]]" (a non-existent namespace).
    The "[[Category:" prefix is protected; the category NAME is still translated.
  * Template names were translated ({{Hormones}} -> {{హార్మోన్లు}}) or the
    template was dropped ({{shy}}, {{prime}}). Parameter-less templates and
    structural templates ({{reflist}}, {{refbegin}}, {{clear}}, ...) are now
    protected whole.
  * Protected pieces that themselves contain tokens (a {{reflist|refs=<ref>..}}
    wraps ref tokens) were restored only one level deep.
  * Nothing checked the result. validate() compares the structure of the source
    chunk with the translated chunk so a damaged answer is retried.
"""

import re

from wikitext_utils import (
    file_link_is_malformed, file_opener_re, find_link_end, multi_paragraph_file_names,
    split_params, strip_comments,
)

TOKEN_RE = re.compile(r"@@\s*K(\d+)\s*@@")

# ---- plain patterns ---------------------------------------------------------

_REF_PATTERNS = [
    r"<ref\b[^>]*?/>",
    r"<ref\b[^>]*>.*?</ref>",
]
_TAG_PATTERNS = [
    r"<chem\b[^>]*>.*?</chem>",
    r"<math\b[^>]*>.*?</math>",
    r"<ce\b[^>]*>.*?</ce>",
    r"<nowiki\b[^>]*>.*?</nowiki>",
    *_REF_PATTERNS,
    r"</?gallery\b[^>]*>",
    r"</?references\b[^>]*>",
    # gallery lines: "File:Name.jpg|caption" -> protect "File:Name.jpg|"
    r"^[ \t]*(?:File|Image)\s*:[^|\n]*\|?",
    # "[[Category:" prefix (the category name after it is translated)
    r"\[\[\s*Category\s*:",
]
PROTECT_TAGS_RE = re.compile("|".join(_TAG_PATTERNS), re.S | re.I | re.M)
_NO_REF_TAGS_RE = re.compile(
    "|".join(p for p in _TAG_PATTERNS if p not in _REF_PATTERNS), re.S | re.I | re.M
)

# {{chem2|..}}, {{math|..}} ... (content must stay byte-identical)
_PROTECT_TEMPLATE_HEAD = re.compile(r"\{\{\s*(?:chem2|chem|ce|math|mvar)\s*[|}]", re.I)

# Whole-template protection: structural / name-only templates that carry no
# translatable prose.
_NAME_ONLY_RE = re.compile(r"\{\{\s*[^{}|:\n<>]{1,80}\s*\}\}")
_STRUCTURAL_HEAD = re.compile(
    r"\{\{\s*(?:reflist|refbegin|refend|notelist|clear|clear left|clear right|pb|shy|nbsp|prime|"
    r"div col|div col end|colend|defaultsort\s*:|displaytitle\s*:|use [a-z ]+ dates|use [a-z ]+ english)\b",
    re.I,
)

_OPTION_RE = re.compile(
    r"^(?:thumb|thumbnail|frameless|frame|framed|right|left|center|centre|none|border|baseline|"
    r"sub|super|top|text-top|middle|bottom|text-bottom|upright(?:\s*=\s*[\d.]+)?|"
    r"x?\d+(?:x\d+)?px|alt\s*=.*|link\s*=.*|class\s*=.*|lang\s*=.*|page\s*=.*|thumbtime\s*=.*)$",
    re.I | re.S,
)


def _template_end(text, start):
    depth, j, n = 0, start, len(text)
    while j < n:
        if text.startswith("{{", j):
            depth += 1
            j += 2
        elif text.startswith("}}", j):
            depth -= 1
            j += 2
            if depth == 0:
                return j
        else:
            j += 1
    return -1


def _split_image_link(chunk):
    """chunk == '[[File:..]]'. Returns (prefix, caption, suffix) where prefix is
    '[[File:name|opts|' (or the whole link when there is no caption) and
    caption is the free text, which is the only part sent for translation."""
    inner = chunk[2:-2]
    parts = split_params(inner)
    k = 1
    while k < len(parts) and _OPTION_RE.match(parts[k].strip()):
        k += 1
    if k >= len(parts):
        return chunk, "", ""
    caption = "|".join(parts[k:])
    prefix = "[[" + "|".join(parts[:k]) + "|"
    return prefix, caption, "]]"


def protect(text, protect_refs=True):
    """Replace markup that must not change by @@K<n>@@ tokens.
    protect_refs=False lets the model translate <ref> bodies.
    Returns (protected_text, store)."""
    store = []

    def put(piece):
        store.append(piece)
        return f"@@K{len(store) - 1}@@"

    # 1. image links: protect prefix + closing brackets, keep the caption open
    out = []
    i = 0
    while True:
        m = re.compile(r"\[\[\s*(?:File|Image)\s*:", re.I).search(text, i)
        if not m:
            out.append(text[i:])
            break
        end = find_link_end(text, m.start())
        if end == -1:
            out.append(text[i:m.end()])
            i = m.end()
            continue
        out.append(text[i:m.start()])
        chunk = text[m.start():end]
        prefix, caption, suffix = _split_image_link(chunk)
        if caption:
            out.append(put(prefix) + caption + put(suffix))
        else:
            out.append(put(chunk))
        i = end
    text = "".join(out)

    # 2. tags (refs, math, chem, gallery, categories, ...)
    tags_re = PROTECT_TAGS_RE if protect_refs else _NO_REF_TAGS_RE
    text = tags_re.sub(lambda m: put(m.group(0)), text)

    # 3. templates with balanced braces
    # (both patterns are case-insensitive: matching on text.lower() would shift indexes
    # for characters whose lowercase has a different length, e.g. "İ")
    out, i, n = [], 0, len(text)
    while i < n:
        if text.startswith("{{", i) and (
            _PROTECT_TEMPLATE_HEAD.match(text, i) or _STRUCTURAL_HEAD.match(text, i)
        ):
            end = _template_end(text, i)
            if end != -1:
                out.append(put(text[i:end]))
                i = end
                continue
        out.append(text[i])
        i += 1
    text = "".join(out)

    # 4. bare {{Name}} templates (navboxes, {{shy}}, ...): translating the name
    #    breaks them, and dropping them loses them
    text = _NAME_ONLY_RE.sub(lambda m: put(m.group(0)), text)

    return text, store


def restore(text, store):
    """Put the protected pieces back (nested tokens included).
    Returns (text, missing_indexes)."""
    seen = set()

    def repl(m):
        k = int(m.group(1))
        if k < len(store):
            seen.add(k)
            return store[k]
        return m.group(0)

    for _ in range(6):  # a protected piece may itself contain tokens
        new = TOKEN_RE.sub(repl, text)
        if new == text:
            break
        text = new
    missing = [k for k in range(len(store)) if k not in seen]
    return text, missing


def reinsert_missing(protected, output, missing):
    """The model sometimes drops a few @@K tokens (usually a <ref> that ends a
    sentence). Rather than failing the whole article, each dropped token is put
    back at the position that corresponds to its place in the source: between the
    nearest tokens that DID survive, at the same relative distance, moved on to
    the next word boundary. Returns the repaired model output (tokens still
    unresolved; call restore() afterwards, and validate() as usual)."""
    src_pos = {int(m.group(1)): m.start() for m in TOKEN_RE.finditer(protected)}
    for k in sorted(missing):
        if k not in src_pos:
            continue
        out_pos = {int(m.group(1)): (m.start(), m.end()) for m in TOKEN_RE.finditer(output)}
        sp = src_pos[k]
        before = [j for j in out_pos if j in src_pos and src_pos[j] < sp]
        after = [j for j in out_pos if j in src_pos and src_pos[j] > sp]
        prev = max(before, key=lambda j: src_pos[j]) if before else None
        nxt = min(after, key=lambda j: src_pos[j]) if after else None
        a = out_pos[prev][1] if prev is not None else 0
        b = out_pos[nxt][0] if nxt is not None else len(output)
        sa = (src_pos[prev] + len(f"@@K{prev}@@")) if prev is not None else 0
        sb = src_pos[nxt] if nxt is not None else len(protected)
        frac = (sp - sa) / max(sb - sa, 1)
        pos = a + int((b - a) * min(max(frac, 0.0), 1.0))
        if 0 < pos < len(output) and not output[pos - 1].isspace() and not output[pos].isspace():
            ws = re.compile(r"\s").search(output, pos)
            pos = ws.start() if ws and ws.start() <= b else min(b, len(output))
        output = output[:pos] + f"@@K{k}@@" + output[pos:]
    return output


# ---- structural validation ---------------------------------------------------

_URL_RE = re.compile(r"https?://[^\s\]|<>}\"']+")
_HEADING_RE = re.compile(r"(?m)^(={2,6})[^=\n].*?\1[ \t]*$")


def _count(rx, s):
    return len(rx.findall(s))


def signature(text):
    """Counts of the structural elements that translation must not change.
    ('[[' / ']]' are NOT compared for equality: the translator legitimately
    merges or drops a few plain wikilinks; see validate() for the link check.)"""
    return {
        "{{": text.count("{{"),
        "}}": text.count("}}"),
        "<ref": _count(re.compile(r"<ref\b", re.I), text),
        "</ref>": _count(re.compile(r"</ref\s*>", re.I), text),
        "file links": _count(re.compile(r"\[\[\s*(?:File|Image)\s*:", re.I), text),
        "category links": _count(re.compile(r"\[\[\s*Category\s*:", re.I), text),
        "table start": _count(re.compile(r"(?m)^\{\|"), text),
        "table end": _count(re.compile(r"(?m)^\|\}"), text),
        "table rows": _count(re.compile(r"(?m)^\|-"), text),
        "headings": _count(_HEADING_RE, text),
        "<references": _count(re.compile(r"<references\b", re.I), text),
        "<gallery": _count(re.compile(r"<gallery\b", re.I), text),
    }


def validate(source, translated):
    """Problems that mean the translation damaged the markup (empty list = ok).
    `source` and `translated` are the chunk before protection and after
    restoration."""
    problems = []
    source = strip_comments(source)       # comments are invisible and often not kept
    translated = strip_comments(translated)
    a, b = signature(source), signature(translated)
    for key in a:
        if a[key] != b[key]:
            problems.append(f"{key}: source has {a[key]}, translation has {b[key]}")
    # plain wikilinks: balanced, and not massively dropped
    t_open, t_close = translated.count("[["), translated.count("]]")
    if source.count("[[") == source.count("]]") and t_open != t_close:
        problems.append(f"[[ and ]] are unbalanced in the translation ({t_open} vs {t_close})")
    if source.count("[[") >= 10 and t_open < 0.85 * source.count("[["):
        problems.append(f"{source.count('[[') - t_open} of {source.count('[[')} wikilinks were lost")
    # truncated / summarised output: compare the amount of PROSE (references and templates
    # are protected and identical, so they are left out of the comparison)
    def prose(s):
        s = re.sub(r"<ref\b[^>]*/>|<ref\b[^>]*>.*?</ref>", "", s, flags=re.S | re.I)
        s = re.sub(r"\{\{[^{}]*\}\}", "", s)
        return len(re.sub(r"\s+", "", s))

    ps, pt = prose(source), prose(translated)
    if ps > 400 and pt < 0.35 * ps:
        problems.append(f"translation is much shorter than the source ({pt} vs {ps} characters of text)")
    # counts alone cannot see a MOVED image prefix; check every image link is well formed
    allow = multi_paragraph_file_names(source)      # captions that have paragraphs in the source too
    for m in file_opener_re().finditer(translated):
        if file_link_is_malformed(translated, m.start(), allow):
            problems.append("malformed image link near: " + translated[m.start():m.start() + 50].replace("\n", " "))
            break
    src_urls = set(_URL_RE.findall(source))
    out_urls = set(_URL_RE.findall(translated))
    missing = [u for u in src_urls if u not in out_urls]
    if missing:
        problems.append(f"{len(missing)} URL(s) changed or lost, e.g. {missing[0][:80]}")
    if translated.count("@@K") or TOKEN_RE.search(translated):
        problems.append("unresolved @@K tokens left in the translation")
    # a stray namespace such as [[వర్గం: / [[దస్త్రం: (non-ASCII namespace before ':')
    if re.search(r"\[\[\s*[^\x00-\x7f\]\[|:\n]{2,20}\s*:", translated) and \
            not re.search(r"\[\[\s*[^\x00-\x7f\]\[|:\n]{2,20}\s*:", source):
        problems.append("a link namespace was translated (e.g. [[వర్గం:...]])")
    return problems
