"""
sanitize.py

Converts English-Wikipedia-flavoured wikitext (already translated into
Telugu, templates/markup left untouched by the translator) into markup that
renders correctly on LTRC SciWiki.

Why this exists:
SciWiki (MediaWiki 1.43) has the Cite extension (so <ref>/<references /> work
natively) and ParserFunctions/Scribunto are installed, but NONE of the
Wikipedia citation/formatting templates exist there, and InstantCommons is
off. When MediaWiki hits an unresolved {{template}}, it silently drops every
parameter and shows only a red link to "Template:X".

This module walks the wikitext, resolves every {{template}} bottom-up using a
brace-depth parser, and re-renders each one as plain/native MediaWiki markup
that needs no external template definition.

Changes in this version:
  * Bengali labels replaced with Telugu (HATNOTE_LABELS, WEBARCHIVE_LABEL).
  * _generic_fallback no longer returns junk values such as "yes"/"no" from
    unknown templates (e.g. {{pp-semi-indef|small=yes}}).
  * {{rp|105}} page-number templates and page-protection templates dropped.
  * {{val}} and {{convert}} keep ranges (4–75 %, 1000 – 1100 °C).
  * UNHANDLED counter records every template that still hits the fallback,
    so handlers can be written by frequency.
"""

import re
from collections import Counter

# Template names (normalized) that hit the generic fallback, with counts.
UNHANDLED = Counter()


# ============================================================
# Brace / bracket aware parsing helpers
# ============================================================

def _find_template_end(text, start):
    """start points at the opening '{{'. Returns index right after the matching '}}'."""
    depth = 0
    i = start
    n = len(text)
    while i < n:
        if text[i:i + 2] == "{{":
            depth += 1
            i += 2
            continue
        if text[i:i + 2] == "}}":
            depth -= 1
            i += 2
            if depth == 0:
                return i
            continue
        i += 1
    return n


def _find_link_end(text, start):
    """start points at the opening '[['. Returns index right after the matching ']]'."""
    depth = 0
    i = start
    n = len(text)
    while i < n:
        if text[i:i + 2] == "[[":
            depth += 1
            i += 2
            continue
        if text[i:i + 2] == "]]":
            depth -= 1
            i += 2
            if depth == 0:
                return i
            continue
        i += 1
    return n


def _split_top_level(s, sep="|"):
    """Split on `sep` but skip over anything nested inside {{..}} or [[..]]."""
    parts = []
    current = []
    depth_brace = 0
    depth_bracket = 0
    i = 0
    n = len(s)
    while i < n:
        two = s[i:i + 2]
        if two == "{{":
            depth_brace += 1
            current.append(two)
            i += 2
            continue
        if two == "}}":
            depth_brace = max(0, depth_brace - 1)
            current.append(two)
            i += 2
            continue
        if two == "[[":
            depth_bracket += 1
            current.append(two)
            i += 2
            continue
        if two == "]]":
            depth_bracket = max(0, depth_bracket - 1)
            current.append(two)
            i += 2
            continue
        ch = s[i]
        if ch == sep and depth_brace == 0 and depth_bracket == 0:
            parts.append("".join(current))
            current = []
            i += 1
            continue
        current.append(ch)
        i += 1
    parts.append("".join(current))
    return parts


_NAMED_RE = re.compile(r"^\s*([A-Za-z][A-Za-z0-9_ -]{0,40})\s*=(?!=)(.*)$", re.DOTALL)


def _is_named(param):
    return bool(_NAMED_RE.match(param))


def _split_named(param):
    m = _NAMED_RE.match(param)
    if not m:
        return None, param.strip()
    return m.group(1).strip().lower(), m.group(2).strip()


def _positional_only(params):
    return [p.strip() for p in params if not _is_named(p)]


def _named_dict(params):
    out = {}
    for p in params:
        k, v = _split_named(p)
        if k is not None and v:
            out[k] = v
    return out


# \d matches decimal digits of every script (Latin, Bengali, Telugu, ...)
_NUMERIC_RE = re.compile(r"^[+\-−]?\d[\d,.]*$")
_DASHES = ("-", "–", "—", "−", "to", "and")


def _looks_numeric(tok):
    return bool(_NUMERIC_RE.match(tok.strip()))


# ============================================================
# Template category tables
# ============================================================

MAGIC_WORDS = {
    "defaultsort", "displaytitle", "pagename", "basepagename", "namespace",
    "fullpagename", "currentyear", "currentmonth", "currentday", "currentday2",
    "currenttime", "sitename", "server", "revisionid", "lc", "uc", "ucfirst",
    "lcfirst", "padleft", "padright", "formatnum", "plural", "ns",
}

DROP_ALWAYS = {
    "short description", "use dmy dates", "use mdy dates", "use british english",
    "use american english", "use australian english", "use indian english",
    "use canadian english", "featured article", "good article",
    "authority control", "portal bar", "portal", "commons category",
    "commonscat", "commons", "pd-notice", "div col", "div col end", "colend",
    "columns-list", "clear", "catalogs", "sfnref", "multiple image",
    "image frame", "legend", "redirect", "redirect2", "redirect-distinguish",
    "distinguish", "for", "otheruses", "otheruses4", "other uses", "about",
    "self-published inline", "citation needed", "cn", "when", "who", "clarify",
    "better source needed", "image", "gallery", "stack",
    # added: page-number / maintenance / protection templates
    "rp", "page needed", "pp", "pp-semi-indef", "pp-protected", "pp-semi",
    "pp-move", "pp-vandalism", "very long", "toc limit", "cleanup",
    "expand section", "main other", "cite check", "refimprove",
}

# Any template whose normalized name starts with one of these is dropped.
DROP_PREFIXES = ("pp-", "navbox", "use ", "cs1 ", "good ", "featured ", "wikipedia ")

HATNOTE_LABELS = {
    "main": "ప్రధాన వ్యాసం",
    "main article": "ప్రధాన వ్యాసం",
    "further": "మరింత సమాచారం",
    "see also": "ఇవి కూడా చూడండి",
}

WEBARCHIVE_LABEL = "ఆర్కైవ్ చేసిన కాపీ"

CITATION_NAMES = {
    "cite journal", "cite web", "cite book", "cite news", "citation",
    "cite magazine", "cite encyclopedia", "cite conference", "cite av media",
    "cite press release", "cite arxiv", "cite arxiv2", "cite simbad",
    "cite thesis", "cite report", "cite interview", "cite court",
    "cite speech", "cite podcast", "cite techreport", "cite document",
}


def _passthrough_inline_fmt(open_tag, close_tag):
    def fn(params):
        pos = _positional_only(params)
        return f"{open_tag}{pos[0]}{close_tag}" if pos else ""
    return fn


def _format_convert(params):
    """{{convert|1000|–|1100|°C|...}} -> '1000 – 1100 °C' (keeps ranges)."""
    pos = _positional_only(params)
    if not pos:
        return ""
    tokens = []
    i = 0
    while i < len(pos) and (
        _looks_numeric(pos[i]) or pos[i].lower() in ("x", "×") or pos[i].lower() in _DASHES
    ):
        tokens.append(pos[i])
        i += 1
    if i < len(pos):
        tokens.append(pos[i])  # the unit
    return " ".join(tokens) if tokens else pos[-1]


def _format_val(params):
    """{{val|4|–|75|u=%}} -> '4–75 %' ; {{val|1.5|0.2}} -> '1.5 ± 0.2'."""
    pos = _positional_only(params)
    named = _named_dict(params)
    if len(pos) >= 3 and pos[1] in _DASHES:
        main = f"{pos[0]}–{pos[2]}"
    elif len(pos) >= 2:
        main = f"{pos[0]} ± {pos[1]}"
    elif pos:
        main = pos[0]
    else:
        main = ""
    if named.get("e"):
        main += f"×10^{named['e']}"
    unit = named.get("u") or named.get("ul")
    if unit:
        main += f" {unit}"
    return main.strip()


def _format_ra(params):
    pos = _positional_only(params)
    labels = ["h", "m", "s"]
    return " ".join(p + labels[i] for i, p in enumerate(pos[:3]))


def _format_dec(params):
    pos = _positional_only(params)
    labels = ["°", "′", "″"]
    return " ".join(p + labels[i] for i, p in enumerate(pos[:3]))


def _format_ipa(params):
    pos = _positional_only(params)
    tokens = ["" if p.strip() == "-" else p for p in pos]
    joined = "".join(tokens)
    return f"IPA: /{joined}/" if joined else ""


def _format_r(params):
    pos = _positional_only(params)
    out = []
    for p in pos:
        p = p.strip()
        if not p or re.fullmatch(r"[A-Za-z]", p):
            continue
        out.append(f'<ref name="{p}" />')
    return "".join(out)


def _clean_ref_name(name):
    if name is None:
        return None
    return name.strip().strip('"').strip("'").strip() or None


def _format_ref_template(default_group=None):
    """Shared renderer for {{efn}} and {{refn}}; both compile to plain <ref>."""

    def fn(params):
        named = _named_dict(params)
        pos = _positional_only(params)
        name = _clean_ref_name(named.get("name"))
        group = named.get("group") or default_group
        content = pos[0] if pos else ""
        attrs = ""
        if group:
            attrs += f' group="{group}"'
        if name:
            attrs += f' name="{name}"'
        if content:
            return f"<ref{attrs}>{content}</ref>"
        if name:
            return f"<ref{attrs} />"
        return ""
    return fn


def _format_reflist(default_group=None):
    def fn(params):
        named = _named_dict(params)
        group = named.get("group") or default_group
        group_attr = f' group="{group}"' if group else ""
        tag = f"<references{group_attr} />"
        refs_val = named.get("refs") or named.get("notes")
        return f"{refs_val}\n{tag}" if refs_val else tag
    return fn


_YEAR_RE = re.compile(r"^\d{4}[a-z]?$")


def _format_harv(params):
    pos = _positional_only(params)
    named = _named_dict(params)
    authors = list(pos)
    year = None
    if authors and _YEAR_RE.match(authors[-1]):
        year = authors.pop()
    pieces = []
    if authors:
        pieces.append(", ".join(authors))
    if year:
        pieces.append(year)
    if named.get("p"):
        pieces.append(f"p. {named['p']}")
    if named.get("pp"):
        pieces.append(f"pp. {named['pp']}")
    if named.get("loc"):
        pieces.append(named["loc"])
    return f"({', '.join(pieces)})" if pieces else ""


def _format_hatnote(label):
    def fn(params):
        pos = _positional_only(params)
        if not pos:
            return ""
        return f"''{label}: {', '.join(pos)}''"
    return fn


def _format_webarchive(params):
    named = _named_dict(params)
    url = named.get("url")
    if not url:
        return ""
    return f"[{url} {WEBARCHIVE_LABEL}]"


def _prettify_infobox_name(name_raw):
    rest = name_raw.split(None, 1)
    label = rest[1] if len(rest) > 1 else ""
    return label.strip().title() if label else "సమాచార పెట్టె"


_SKIP_INFOBOX_KEYS = ("image", "caption", "map", "logo", "alt", "photo", "flag", "signature", "footnotes")


def _format_infobox(name_raw, params):
    named_order = []
    for p in params:
        k, v = _split_named(p)
        if k and v:
            named_order.append((k, v))
    header = None
    rows = []
    for k, v in named_order:
        if k == "name":
            header = v
            continue
        if any(skip in k for skip in _SKIP_INFOBOX_KEYS):
            continue
        rows.append((k, v))
    if not rows and not header:
        return ""
    if header is None:
        header = _prettify_infobox_name(name_raw)
    out = ['{| class="wikitable"', f'! colspan="2" | {header}']
    for k, v in rows:
        out.append("|-")
        out.append(f"| '''{k}''' || {v}")
    out.append("|}")
    return "\n".join(out)


def _format_citation(params):
    named = _named_dict(params)

    def get(*keys):
        for k in keys:
            if named.get(k):
                return named[k]
        return None

    title = get("title")
    url = get("url", "archive-url", "chapter-url")
    journal = get("journal", "work", "website", "newspaper", "magazine", "encyclopedia")
    publisher = get("publisher")
    date = get("date", "year")
    volume = get("volume")
    issue = get("issue", "number")
    pages = get("pages", "page")
    isbn = get("isbn")
    doi = get("doi")

    authors = []
    if named.get("author"):
        authors.append(named["author"])
    else:
        for i in range(1, 10):
            suffix = "" if i == 1 else str(i)
            last = named.get(f"last{suffix}")
            first = named.get(f"first{suffix}")
            if not last and not first:
                break
            authors.append(", ".join(x for x in (last, first) if x))

    title_part = f'"{title}"' if title else ""
    if url and title:
        title_part = f"[{url} {title}]"
    elif url and not title:
        title_part = url

    pieces = []
    if authors:
        pieces.append("; ".join(authors))
    if date:
        pieces.append(f"({date})")
    if title_part:
        pieces.append(title_part)
    if journal:
        pieces.append(f"''{journal}''")
    vip = [x for x in (volume, f"({issue})" if issue else None, pages) if x]
    if vip:
        pieces.append(" ".join(vip))
    if publisher and not journal:
        pieces.append(publisher)
    if isbn:
        pieces.append(f"ISBN {isbn}")
    if doi:
        pieces.append(f"doi:[https://doi.org/{doi} {doi}]")

    if not pieces:
        # Unrecognised/translated parameter names: keep whatever text exists
        # so the surrounding <ref> is never empty (empty ref = Cite error).
        skip = {"access-date", "accessdate", "archive-date", "archivedate",
                "url-status", "language", "df", "mode", "ref", "archive-url"}
        vals = [v for k, v in named.items() if k not in skip and v.lower() not in _JUNK_VALUES]
        return ". ".join(vals) + ("." if vals else "")

    return ". ".join(pieces) + "."


_DISPATCH = None


def _build_dispatch():
    d = {}
    for name in DROP_ALWAYS:
        d[name] = lambda params: ""
    for name in CITATION_NAMES:
        d[name] = _format_citation
    d["reflist"] = _format_reflist(None)
    for name in ("notelist", "notelist-ua", "notelist-lr", "notelist-ur"):
        d[name] = _format_reflist("note")
    for name in ("efn", "efn-ua", "efn-lr", "efn-ur"):
        d[name] = _format_ref_template("note")
    d["refn"] = _format_ref_template(None)
    for name in ("sfn", "harvnb", "harv", "sfnp"):
        d[name] = _format_harv
    d["r"] = _format_r
    for name in ("nobr", "nowrap"):
        d[name] = lambda params: (_positional_only(params) or [""])[0]
    d["small"] = _passthrough_inline_fmt("<small>", "</small>")
    d["sup"] = _passthrough_inline_fmt("<sup>", "</sup>")
    d["sub"] = _passthrough_inline_fmt("<sub>", "</sub>")
    for name in ("convert", "cvt"):
        d[name] = _format_convert
    d["val"] = _format_val
    d["ra"] = _format_ra
    d["dec"] = _format_dec
    d["ipac-en"] = _format_ipa
    d["lang"] = lambda params: (_positional_only(params) or [""])[-1]
    d["ill"] = lambda params: (_positional_only(params) or [""])[0]
    d["sfrac"] = lambda params: "/".join(_positional_only(params))
    d["nbsp"] = lambda params: "&nbsp;"
    d["snd"] = lambda params: " – "
    d["webarchive"] = _format_webarchive

    # Citation-only Wikipedia templates. These templates may occur inside
    # <ref> definitions. Their positional parameters are template controls,
    # not article prose. In particular, {{NUBASE2020|ref}} must NOT become
    # the literal word "ref".
    for name in (
        "nubase2020",
        "greenwood&earnshaw1st",
        "nndc",
    ):
        d[name] = lambda params: ""
    for name, label in HATNOTE_LABELS.items():
        d[name] = _format_hatnote(label)
    return d


def _normalize_name(name_raw):
    return re.sub(r"[_\s]+", " ", name_raw.strip()).lower()


_JUNK_VALUES = {"yes", "no", "y", "n", "true", "false", "left", "right", "center"}
_TEXT_KEYS = ("text", "quote", "content")


def _generic_fallback(params):
    """Last resort for templates with no handler. Only returns something that
    looks like real content; never a bare flag such as 'yes' from
    {{pp-semi-indef|small=yes}}."""
    pos = [p for p in _positional_only(params) if p and p.lower() not in _JUNK_VALUES]
    if pos:
        return pos[-1]
    named = _named_dict(params)
    for k in _TEXT_KEYS:
        if named.get(k):
            return named[k]
    return ""


def _render_template(raw_inner):
    global _DISPATCH
    if _DISPATCH is None:
        _DISPATCH = _build_dispatch()

    parts = _split_top_level(raw_inner, "|")
    name_raw = parts[0].strip()
    params_raw = parts[1:]

    first_segment = name_raw.split(":", 1)[0].strip().lower()
    if name_raw.startswith("#") or first_segment in MAGIC_WORDS:
        return "{{" + raw_inner + "}}"

    if name_raw == "!":
        return "|"
    if name_raw == "=":
        return "="

    name = _normalize_name(name_raw)

    if name.startswith(DROP_PREFIXES):
        return ""

    resolved_params = [_resolve_templates(p) for p in params_raw]

    if name.startswith("infobox"):
        return _format_infobox(name_raw, resolved_params)

    handler = _DISPATCH.get(name)
    if handler is not None:
        return handler(resolved_params)

    UNHANDLED[name] += 1
    return _generic_fallback(resolved_params)


def _resolve_templates(text):
    out = []
    i = 0
    n = len(text)
    while i < n:
        if text[i:i + 2] == "{{":
            end = _find_template_end(text, i)
            raw_inner = text[i + 2:end - 2]
            out.append(_render_template(raw_inner))
            i = end
            continue
        out.append(text[i])
        i += 1
    return "".join(out)


# ============================================================
# Images: drop [[File:...]] / [[Image:...]] (no InstantCommons on SciWiki)
# ============================================================

_FILE_PREFIX_RE = re.compile(r"^\[\[\s*(file|image)\s*:", re.IGNORECASE)
_REF_TAG_RE = re.compile(r"<ref\b[^>]*(?<!/)>.*?</ref>|<ref\b[^>]*/\s*>", re.IGNORECASE | re.DOTALL)


def _strip_images(text):
    """Drop image markup but rescue any <ref> tags living in the caption."""
    out = []
    i = 0
    n = len(text)
    while i < n:
        if text[i:i + 2] == "[[":
            end = _find_link_end(text, i)
            chunk = text[i:end]
            if _FILE_PREFIX_RE.match(chunk):
                rescued_refs = _REF_TAG_RE.findall(chunk)
                if rescued_refs:
                    out.append("".join(rescued_refs))
                i = end
                continue
            out.append(chunk)
            i = end
            continue
        out.append(text[i])
        i += 1
    return "".join(out)


# ============================================================
# Orphaned <ref name="X" /> repair
# ============================================================

_INDIC_DIGIT_BLOCKS = [
    "০১২৩৪৫৬৭৮৯",  # Bengali
    "०१२३४५६७८९",  # Devanagari
    "੦੧੨੩੪੫੬੭੮੯",  # Gurmukhi
    "૦૧૨૩૪૫૬૭૮૯",  # Gujarati
    "୦୧୨୩୪୫୬୭୮୯",  # Oriya
    "౦౧౨౩౪౫౬౭౮౯",  # Telugu
    "೦೧೨೩೪೫೬೭೮೯",  # Kannada
    "൦൧൨൩൪൫൬൭൮൯",  # Malayalam
    "௦௧௨௩௪௫௬௭௮௯",  # Tamil
]
_INDIC_DIGITS = str.maketrans(
    "".join(_INDIC_DIGIT_BLOCKS),
    "0123456789" * len(_INDIC_DIGIT_BLOCKS),
)

_FULL_REF_RE = re.compile(
    r'<ref\s+name\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s"\'/>]+))[^>]*(?<!/)>(.*?)</ref>',
    re.IGNORECASE | re.DOTALL,
)
_SELF_REF_RE = re.compile(
    r'<ref\s+name\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s"\'/>]+))[^>]*/\s*>',
    re.IGNORECASE,
)
# <ref> structure repair
_REF_TOKEN_RE = re.compile(
    r"<\s*(/?)\s*ref\b([^<>]*?)(/?)\s*>",
    re.IGNORECASE,
)

_EMPTY_UNNAMED_REF_RE = re.compile(
    r"<ref\b(?![^<>]*\bname\s*=)[^<>]*(?<!/)>\s*</ref\s*>",
    re.IGNORECASE,
)

_UNNAMED_SELF_REF_RE = re.compile(
    r"<ref\b(?![^<>]*\bname\s*=)[^<>]*/\s*>",
    re.IGNORECASE,
)

_EMPTY_NAMED_REF_RE = re.compile(
    r'<ref\s+name\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s"\'/>]+))[^>]*>\s*</ref\s*>',
    re.IGNORECASE | re.DOTALL,
)


def _ref_name_of(m):
    return m.group(1) or m.group(2) or m.group(3)


def _norm_ref_name(name):
    return name.translate(_INDIC_DIGITS)


def _repair_refs(text, raw_text=None):
    # --------------------------------------------------------
    # 0. Empty named refs are NOT valid definitions.
    #
    # Example:
    #   <ref name="G&E"></ref>
    #
    # Convert them to self-closing refs so the normal recovery
    # logic below can either:
    #   a) recover the definition from raw English, or
    #   b) remove the reference if no definition exists.
    # --------------------------------------------------------
    text = _EMPTY_NAMED_REF_RE.sub(
        lambda m: f'<ref name="{_ref_name_of(m)}" />',
        text,
    )

    def defined_names(t):
        return {
            _ref_name_of(m)
            for m in _FULL_REF_RE.finditer(t)
            if m.group(4).strip()
        }

    # --------------------------------------------------------
    # 1. Find valid reference definitions already present
    # --------------------------------------------------------
    defined = defined_names(text)

    defined_norm = {}
    for n in defined:
        defined_norm.setdefault(_norm_ref_name(n), n)

    # --------------------------------------------------------
    # 2. Repair reference-name digit drift
    #
    # Example:
    #   <ref name="s४०" />
    #   <ref name="s40">...</ref>
    #
    # Both normalize to s40.
    # --------------------------------------------------------
    def fix_digit_drift(m):
        n = _ref_name_of(m)

        if n in defined:
            return m.group(0)

        target = defined_norm.get(_norm_ref_name(n))

        return (
            f'<ref name="{target}" />'
            if target
            else m.group(0)
        )

    text = _SELF_REF_RE.sub(fix_digit_drift, text)

    # --------------------------------------------------------
    # 3. Recover missing definitions from raw English
    # --------------------------------------------------------
    if raw_text:
        defined = defined_names(text)

        raw_by_name = {}
        raw_by_norm = {}

        for m in _FULL_REF_RE.finditer(raw_text):
            n = _ref_name_of(m)
            content = m.group(4)

            raw_by_name.setdefault(n, content)
            raw_by_norm.setdefault(_norm_ref_name(n), content)

        filled = set()

        def fill_from_raw(m):
            n = _ref_name_of(m)

            # Already has a definition
            if n in defined:
                return m.group(0)

            # Already recovered during this pass
            if n in filled:
                return m.group(0)

            content = (
                raw_by_name.get(n)
                or raw_by_norm.get(_norm_ref_name(n))
            )

            # No definition exists in raw English
            if content is None or not content.strip():
                return m.group(0)

            filled.add(n)

            return f'<ref name="{n}">{content}</ref>'

        text = _SELF_REF_RE.sub(fill_from_raw, text)

    # --------------------------------------------------------
    # 4. Remove named refs that still have no definition
    #
    # Example:
    #   <ref name="G&E" />
    #
    # If G&E could not be recovered from the English source,
    # remove it rather than uploading a broken citation.
    # --------------------------------------------------------
    defined = defined_names(text)

    def drop_unrecoverable(m):
        n = _ref_name_of(m)

        return (
            m.group(0)
            if n in defined
            else ""
        )

    text = _SELF_REF_RE.sub(drop_unrecoverable, text)

    return text

def _fix_refs(text):
    # 1. Unnamed refs with no content are always invalid -> remove.
    text = _EMPTY_UNNAMED_REF_RE.sub("", text)
    text = _UNNAMED_SELF_REF_RE.sub("", text)

    # 2. Walk every <ref ...>, </ref>, <ref ... /> token and balance them.
    tokens = list(_REF_TOKEN_RE.finditer(text))
    edits = []  # (start, end, replacement)
    open_tok = None

    def close_pos(tok, limit):
        nl = text.find("\n", tok.end())
        if nl == -1:
            nl = len(text)
        return min(nl, limit)

    for tok in tokens:
        is_close = tok.group(1) == "/"
        is_self = tok.group(3) == "/" and not is_close
        if is_close:
            if open_tok is None:
                edits.append((tok.start(), tok.end(), ""))  # stray </ref>
            else:
                open_tok = None
        elif is_self:
            continue
        else:
            if open_tok is not None:
                # previous <ref> never closed -> close it before this one
                p = close_pos(open_tok, tok.start())
                edits.append((p, p, "</ref>"))
            open_tok = tok

    if open_tok is not None:
        p = close_pos(open_tok, len(text))
        edits.append((p, p, "</ref>"))

    for s, e, rep in sorted(edits, key=lambda x: x[0], reverse=True):
        text = text[:s] + rep + text[e:]

    return text


_STRAY_FLAG_LINE_RE = re.compile(r"^[ \t]*(yes|no)[ \t]*$\n?", re.IGNORECASE | re.MULTILINE)


def _remove_stray_lines(text):
    """Safety net: lines consisting only of 'yes'/'no' (template leftovers
    that were already baked into the translated text before sanitizing)."""
    return _STRAY_FLAG_LINE_RE.sub("", text)


def _collapse_blank_lines(text):
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip() + "\n"


def sanitize_for_sciwiki(text, raw_text=None):
    """
    Convert translated Wikipedia wikitext into SciWiki-compatible markup.

    `raw_text` is the original (untranslated) English wikitext for the same
    article, if available -- only used to recover <ref> definitions that were
    dropped during translation.

    Order matters: templates first (turns {{refn}}/{{efn}} into <ref> tags),
    then dangling ref names are repaired, then images are stripped, then
    stray leftovers and blank-line noise are cleaned.
    """
    text = _resolve_templates(text)
    resolved_raw = _resolve_templates(raw_text) if raw_text else None
    text = _fix_refs(text)
    text = _repair_refs(text, resolved_raw)
    text = _strip_images(text)
    text = _fix_refs(text)
    text = _remove_stray_lines(text)
    text = _collapse_blank_lines(text)
    return text