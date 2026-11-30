"""
wikitext_utils.py

Small, dependency-free helpers for walking MediaWiki wikitext safely.
Used by sanitize.py (and the tests).

Why this exists
---------------
The original sanitizer located the end of a ``{{template}}`` by counting
braces and, when a template was never closed, returned "end of text". One
unclosed ``{{chem2|(CH3)2CHOH`` in a table therefore made the sanitizer treat
everything after it (85 % of the "Glossary of chemical formulae" article) as
the body of that single template, and the generic fallback then threw almost
all of it away.

MediaWiki itself never does that: a ``{{`` without a matching ``}}`` is just
literal text, and the contents of extension tags (``<nowiki>``, ``<math>``,
``<chem>``, ...) and HTML comments are invisible to the template parser, so a
``}}`` inside ``<math>x^{a}_{b}</math>`` cannot close a template. This module
reproduces that behaviour:

  * pair_braces()   -> {open_index: index_after_close} for MATCHED pairs only.
  * split_params()  -> split a template body on top-level ``|``.
  * parse_params()  -> positional / named parameter split, MediaWiki rules
                       (``1=text`` is positional, last duplicate wins).
  * find_link_end() -> matching ``]]`` of a ``[[`` link, or -1.
"""

import re

# Extension tags whose content is opaque to the template preprocessor.
_OPAQUE_TAGS = (
    "nowiki", "pre", "math", "chem", "ce", "syntaxhighlight", "source",
    "score", "hiero", "templatedata", "timeline",
)
_OPAQUE_OPEN_RE = re.compile(
    r"<(" + "|".join(_OPAQUE_TAGS) + r")\b[^<>]*?(/?)>", re.IGNORECASE
)
_REF_OPEN_RE = re.compile(r"<ref\b[^<>]*?(/?)>", re.IGNORECASE)
_REF_TOKEN_RE = re.compile(r"<(/?)ref\b[^<>]*?(/?)>", re.IGNORECASE)


def _skip_opaque(text, i, end):
    """If an HTML comment or an opaque extension tag starts at text[i],
    return the index just past it; otherwise None. An unterminated one is
    treated as literal text here (strip_comments() removes a dangling '<!--'
    marker; MediaWiki itself would hide everything after it)."""
    if text.startswith("<!--", i):
        j = text.find("-->", i + 4, end)
        return j + 3 if j != -1 else None
    m = _OPAQUE_OPEN_RE.match(text, i)
    if not m:
        return None
    if m.group(2) == "/":  # <nowiki />
        return m.end()
    close = re.compile(r"</" + m.group(1) + r"\s*>", re.IGNORECASE).search(
        text, m.end(), end
    )
    return close.end() if close else None


def _find_ref_close(text, start, end):
    """`start` is just after a non self-closing <ref ...>. Return
    (close_tag_start, close_tag_end) of the matching </ref>, honouring nested
    <ref> pairs, or None if there is none."""
    depth = 1
    for m in _REF_TOKEN_RE.finditer(text, start, end):
        is_close = m.group(1) == "/"
        is_self = m.group(2) == "/" and not is_close
        if is_self:
            continue
        if is_close:
            depth -= 1
            if depth == 0:
                return m.start(), m.end()
        else:
            depth += 1
    return None


def _scan(text, start, end, pairs):
    stack = []
    i = start
    while i < end:
        c = text[i]
        if c == "<":
            j = _skip_opaque(text, i, end)
            if j is not None:
                i = j
                continue
            m = _REF_OPEN_RE.match(text, i)
            if m and m.group(1) != "/":
                close = _find_ref_close(text, m.end(), end)
                if close:
                    # A <ref> body is its own scope: an unbalanced brace in
                    # it must not pair with anything outside it.
                    _scan(text, m.end(), close[0], pairs)
                    i = close[1]
                    continue
            i += 1
            continue
        if c == "{":
            if text.startswith("{{{", i):
                # {{{parameter}}} reference: literal, skip it whole if closed
                j = text.find("}}}", i + 3, end)
                if j != -1 and "{{" not in text[i + 3:j]:
                    i = j + 3
                else:
                    i += 1
                continue
            if text.startswith("{{", i):
                stack.append(i)
                i += 2
                continue
        elif c == "}" and text.startswith("}}", i):
            if stack:
                pairs[stack.pop()] = i + 2
            i += 2
            continue
        i += 1
    # anything left on `stack` was never closed -> literal text


def pair_braces(text):
    """Return {index_of_'{{': index_just_after_matching_'}}'}.

    Only properly matched pairs are returned. An unmatched ``{{`` (or ``}}``)
    is left out, i.e. it is plain text."""
    pairs = {}
    _scan(text, 0, len(text), pairs)
    return pairs


def unmatched_openers(text):
    """Indexes of '{{' that have no matching '}}' (diagnostics / repair)."""
    pairs = pair_braces(text)
    out = []
    i = 0
    n = len(text)
    while i < n:
        j = _skip_opaque(text, i, n) if text[i] == "<" else None
        if j is not None:
            i = j
            continue
        if text[i] == "<":
            # attributes of an extension tag are not preprocessed:
            # <ref name="a {{!}} b"> is not an unclosed template
            rm = _REF_OPEN_RE.match(text, i)
            if rm:
                i = rm.end()
                continue
        if text.startswith("{{{", i):
            k = text.find("}}}", i + 3)
            i = k + 3 if k != -1 and "{{" not in text[i + 3:k] else i + 1
            continue
        if text.startswith("{{", i):
            if i not in pairs:
                out.append(i)
            i += 2
            continue
        i += 1
    return out


def find_link_end(text, start):
    """text[start:start+2] == '[['. Return the index after the matching
    ']]', or -1 when the link is never closed."""
    depth = 0
    i = start
    n = len(text)
    while i < n:
        two = text[i:i + 2]
        if two == "[[":
            depth += 1
            i += 2
            continue
        if two == "]]":
            depth -= 1
            i += 2
            if depth == 0:
                return i
            continue
        i += 1
    return -1


_FILE_OPENER_RE = re.compile(r"\[\[\s*(?:File|Image)\s*:", re.IGNORECASE)


def file_opener_re():
    return _FILE_OPENER_RE


def _file_name_at(text, pos):
    m = re.compile(r"\[\[\s*(?:File|Image)\s*:\s*([^|\]\[\n]+)", re.IGNORECASE).match(text, pos)
    return re.sub(r"[_\s]+", " ", m.group(1).strip()).lower() if m else ""


def multi_paragraph_file_names(text):
    """Normalized names of image links whose (properly closed) caption spans
    paragraphs. A caption may legitimately contain blank lines (ICP-MS has a
    caption "A: ...\\n\\nB: ...\\n\\nC: ..."); the same link in a translation
    is then not malformed."""
    names = set()
    for m in _FILE_OPENER_RE.finditer(text):
        end = find_link_end(text, m.start())
        if end != -1 and "\n\n" in text[m.start() + 2:end] \
                and not _FILE_OPENER_RE.search(text[m.start() + 2:end]):
            names.add(_file_name_at(text, m.start()))
    return names


def file_link_is_malformed(text, pos, allow_paragraphs=frozenset()):
    # allow_paragraphs=None: the paragraph criterion is not applied at all
    """True if the '[[File:' at text[pos] does not form a proper image link:
    it never closes, it would contain another '[[File:' opener, or its closing
    ']]' lies beyond a blank line (paragraph break) although the image is not
    in `allow_paragraphs` (names whose caption legitimately has paragraphs in
    the source, see multi_paragraph_file_names). This is what a protected image
    prefix that a translator moved to the wrong place looks like -- it
    swallows the following paragraph into an 'image caption'."""
    end = find_link_end(text, pos)
    body = text[pos + 2:end] if end != -1 else text[pos + 2:]
    if end == -1 or _FILE_OPENER_RE.search(body):
        return True
    if allow_paragraphs is None:
        return False
    return "\n\n" in body and _file_name_at(text, pos) not in allow_paragraphs


def split_params(body, sep="|"):
    """Split a template body (the text between '{{' and '}}') on top-level
    `sep`. Nested templates, [[links]], comments, opaque extension tags and
    whole <ref>...</ref> elements are atomic."""
    pairs = pair_braces(body)
    parts = []
    cur_start = 0
    i = 0
    n = len(body)
    while i < n:
        c = body[i]
        if c == "{" and i in pairs:
            i = pairs[i]
            continue
        if c == "[" and body.startswith("[[", i):
            j = find_link_end(body, i)
            if j != -1:
                i = j
                continue
            i += 2
            continue
        if c == "<":
            j = _skip_opaque(body, i, n)
            if j is not None:
                i = j
                continue
            m = _REF_OPEN_RE.match(body, i)
            if m and m.group(1) != "/":
                close = _find_ref_close(body, m.end(), n)
                if close:
                    i = close[1]
                    continue
            i += 1
            continue
        if c == sep:
            parts.append(body[cur_start:i])
            cur_start = i + 1
        i += 1
    parts.append(body[cur_start:])
    return parts


_KEY_RE = re.compile(r"^\s*([^=\[\]{}<>|\n]{1,60}?)\s*=(?!=)(.*)$", re.DOTALL)


def split_named(param):
    """-> (key, value) for 'key=value'; (None, param) otherwise. Keys are
    lower-cased and stripped, values stripped."""
    m = _KEY_RE.match(param)
    if not m:
        return None, param.strip()
    return m.group(1).strip().lower(), m.group(2).strip()


class Params:
    """Parsed template arguments (MediaWiki semantics).

    pos   : list of positional values, index 0 == parameter 1. Gaps created by
            explicit numbers (``3=x`` with no 2) are ''.
    named : dict of lower-cased name -> value (non-empty and empty alike)
    order : [(key_or_None, value)] in source order, for infobox-style output
    """

    def __init__(self, raw_params):
        explicit = {}
        implicit = []
        self.named = {}
        self.order = []
        for p in raw_params:
            k, v = split_named(p)
            if k is None:
                implicit.append(v)
                self.order.append((None, v))
            elif k.isdigit() and int(k) >= 1:
                explicit[int(k)] = v
                self.order.append((None, v))
            else:
                self.named[k] = v
                self.order.append((k, v))
        pos = {}
        idx = 1
        for v in implicit:
            while idx in explicit:
                idx += 1
            pos[idx] = v
            idx += 1
        pos.update(explicit)
        self.pos = [pos.get(i, "") for i in range(1, (max(pos) if pos else 0) + 1)]

    def get(self, *keys, default=""):
        for k in keys:
            v = self.named.get(k)
            if v:
                return v
        return default

    def nonempty_named(self):
        return {k: v for k, v in self.named.items() if v}


def strip_comments(text):
    """Remove <!-- ... --> comments that are outside <nowiki>/<pre>/<math>."""
    out = []
    i = 0
    n = len(text)
    while i < n:
        if text[i] == "<":
            if text.startswith("<!--", i):
                j = text.find("-->", i + 4)
                if j != -1:
                    i = j + 3
                    continue
                # Unterminated comment: MediaWiki would hide the REST OF THE PAGE. Only the
                # marker is removed so that no article text is ever hidden.
                i += 4
                continue
            else:
                m = _OPAQUE_OPEN_RE.match(text, i)
                if m and m.group(2) != "/":
                    close = re.compile(
                        r"</" + m.group(1) + r"\s*>", re.IGNORECASE
                    ).search(text, m.end())
                    if close:
                        out.append(text[i:close.end()])
                        i = close.end()
                        continue
        out.append(text[i])
        i += 1
    return "".join(out)
