"""
sanitize.py

Converts English-Wikipedia-flavoured wikitext (already translated into
Telugu, templates/markup left untouched by the translator) into markup that
renders correctly on LTRC SciWiki.

Why this exists:
SciWiki (MediaWiki 1.43) has the Cite extension (so <ref>/<references />
work natively) and ParserFunctions/Scribunto are installed, but NONE of the
Wikipedia citation/formatting templates exist there. When MediaWiki hits an
unresolved {{template}}, it silently drops every parameter and shows only a
red link to "Template:X".

This module walks the wikitext, resolves every {{template}} bottom-up using a
brace-depth parser, and re-renders each one as plain/native MediaWiki markup
that needs no external template definition.

Audit fixes in this version (see README "What was fixed"):
  * {{reflist|refs=<ref name=..>..</ref>}} (list-defined references) is now
    emitted as <references>..definitions..</references>. Before, the
    definitions were dumped OUTSIDE <references />, so the References section
    showed only a column of bare "[2] [3] [5]" markers and no list.
  * A {{ with no matching }} is literal text (as in MediaWiki) instead of
    swallowing the rest of the article (wikitext_utils.pair_braces). One
    unclosed {{chem2| used to delete 85 % of "Glossary of chemical formulae".
  * Template parsing ignores <nowiki>/<math>/<chem>/comments and treats each
    <ref> body as its own scope.
  * The generic fallback no longer keeps ONLY <ref> tags (which left runs of
    bare [n][n] markers) and no longer leaks flag values ("section", "9")
    into the text; it keeps every meaningful parameter value.
  * New handlers (template_handlers.py, cite_format.py): isbn, sm, gene,
    meshname, anchor, refbegin/refend, pdb, pdbe-kb2, blockquote, enzymes
    reaction boxes, multiple image, gallery, columns-list, nuclide, sfn, ...
    and a complete CS1 citation formatter (vauthors, PMID, PMC, ISSN,
    edition, place, archive, access date, ...).
  * Translation damage is repaired from the raw English text: translated
    namespace prefixes ([[వర్గం:..]] -> [[Category:..]]), image file names
    that Gemini rewrote, and dropped images.
  * sanitize_with_report() returns what was repaired / dropped / unhandled.

Earlier changes:
  * KEEP_IMAGES (default True): [[File:...]] / [[Image:...]] are no
    longer stripped. This is what removed the infobox image and all body
    images. It needs  $wgUseInstantCommons = true;  in LocalSettings.php
    (or the files uploaded to SciWiki). Verified: ltrc.sciwiki.in serves
    Commons files through InstantCommons. Set KEEP_IMAGES = False to go back
    to the old behaviour (all images removed).
  * Chemical equations: SciWiki cannot render mhchem, so <chem>/<ce>/
    <math chem> are converted to readable HTML. New in this version:
    _{x} -> <sub>, ^{x} -> <sup>, <-> and <=> -> the reversible-arrow
    symbol, "e-" -> e<sup>-</sup>, trailing charges (Fd_{red}-  and
    Fd_{red}(2-)) -> superscripts. Isotope notation still uses Unicode
    superscript/subscript digits as before.
  * {{chem}}, {{chem2}} and {{ce}} templates are now rendered (subscript
    digits, charges) instead of falling through to the generic fallback.
  * UNHANDLED report: every template without a handler is counted, and a
    summary is printed automatically when the script exits. Templates whose
    text was dropped and only <ref> citations kept (the cause of long runs
    of bare [43][44][45]... numbers) are listed separately.
  * DROP_REF_ONLY_FALLBACKS (new, default False): set True to drop those
    ref-only leftovers instead of keeping them.
  * (earlier changes) Telugu labels, {{rp}} / page-protection templates
    dropped, {{val}}/{{convert}} ranges, empty named <ref> repair,
    automatic <references /> insertion.
"""

import atexit
import re
from collections import Counter

import cite_format
import template_handlers
import wikitext_utils as wu

# ------------------------------------------------------------
# Switches
# ------------------------------------------------------------

# Keep [[File:...]] / [[Image:...]]. Requires InstantCommons (or uploaded files).
KEEP_IMAGES = True

# Unknown templates that carry <ref> citations but no renderable text leave
# a bare run of [n][n][n] on the page. False = keep the citations (safe),
# True = drop that clutter.
DROP_REF_ONLY_FALLBACKS = False

# Template names (normalized) that hit the generic fallback, with counts.
UNHANDLED = Counter()
# Subset of the above whose output was ONLY <ref> tags (text was lost).
UNHANDLED_WITH_REFS = Counter()


class SanitizeReport:
    """What sanitize_with_report() did to one article.

    unhandled        template -> count; no dedicated handler, the generic
                     fallback kept every meaningful parameter value
    dropped_meta     template -> count; maintenance/navigation templates that
                     carry no article content (navboxes, {{dead link}} ...)
    dropped_content  [(template, text)] templates dropped although they had
                     parameter text -- review these by hand
    repairs          kind -> count; things fixed (categories, images, braces..)
    warnings         human readable strings
    """

    def __init__(self):
        self.unhandled = Counter()
        self.dropped_meta = Counter()
        self.dropped_content = []
        self.repairs = Counter()
        self.warnings = []

    def as_dict(self):
        return {
            "unhandled": dict(self.unhandled),
            "dropped_meta": dict(self.dropped_meta),
            "dropped_content": [list(x) for x in self.dropped_content],
            "repairs": dict(self.repairs),
            "warnings": list(self.warnings),
        }


_REPORT = SanitizeReport()


def _print_unhandled_report():
    if not UNHANDLED and not UNHANDLED_WITH_REFS:
        return
    print("\n" + "=" * 70)
    print("SANITIZER REPORT: templates with no handler (most frequent first)")
    print("=" * 70)
    for name, count in UNHANDLED.most_common(30):
        print(f"  {count:4d}  {name}")
    if UNHANDLED_WITH_REFS:
        print("\nOf these, only <ref> citations were present (no other text):")
        for name, count in UNHANDLED_WITH_REFS.most_common(30):
            print(f"  {count:4d}  {name}")
    print("=" * 70)


atexit.register(_print_unhandled_report)


# ============================================================
# Brace / bracket aware parsing helpers
#
# The actual scanners live in wikitext_utils.py (a `{{` without a matching
# `}}` is literal text; comments, <nowiki>, <math>, <chem> are opaque; each
# <ref> body is its own scope). These aliases keep the old names working.
# ============================================================

def _find_link_end(text, start):
    """start points at the opening '[['. Returns index right after the matching
    ']]' (len(text) if the link is never closed)."""
    end = wu.find_link_end(text, start)
    return len(text) if end == -1 else end


_split_top_level = wu.split_params
_split_named = wu.split_named


def _positional_only(params):
    """Positional values in order (explicit '1=' style numbers included),
    stripped; gaps are ''."""
    return wu.Params(params).pos


def _named_dict(params):
    """Non-empty named parameters (numeric ones are positional)."""
    return wu.Params(params).nonempty_named()


# \d matches decimal digits of every script (Latin, Bengali, Telugu, ...)
_NUMERIC_RE = re.compile(r"^[+\-\u2212]?\d[\d,.]*$")
_DASHES = ("-", "\u2013", "\u2014", "\u2212", "to", "and")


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

# Templates that carry no article content (page metadata, maintenance and
# navigation tags). Dropping them is intentional and is counted in
# SanitizeReport.dropped_meta. Everything that DOES carry content (images,
# columns-list, multiple image, sister-project links, hatnote links ...) is
# rendered by template_handlers.py instead -- an earlier version listed
# "columns-list", "multiple image", "gallery", "commons", ... here and thereby
# deleted whole bullet lists and all their images.
DROP_ALWAYS = {
    "short description", "use dmy dates", "use mdy dates", "use british english",
    "use american english", "use australian english", "use indian english",
    "use canadian english", "featured article", "good article",
    "authority control", "portal bar", "portal", "pd-notice", "catalogs", "sfnref",
    "harvid", "self-published inline", "citation needed", "cn", "when", "who", "clarify",
    "better source needed",
    # page-number / maintenance / protection templates
    "rp", "page needed", "pp", "pp-semi-indef", "pp-protected", "pp-semi",
    "pp-move", "pp-vandalism", "very long", "toc limit", "cleanup",
    "expand section", "main other", "cite check", "refimprove",
}

# Any template whose normalized name starts with one of these is dropped.
DROP_PREFIXES = ("pp-", "navbox", "use ", "cs1 ", "good ", "featured ", "wikipedia ")

HATNOTE_LABELS = {
    "main": "\u0c2a\u0c4d\u0c30\u0c27\u0c3e\u0c28 \u0c35\u0c4d\u0c2f\u0c3e\u0c38\u0c02",
    "main article": "\u0c2a\u0c4d\u0c30\u0c27\u0c3e\u0c28 \u0c35\u0c4d\u0c2f\u0c3e\u0c38\u0c02",
    "further": "\u0c2e\u0c30\u0c3f\u0c02\u0c24 \u0c38\u0c2e\u0c3e\u0c1a\u0c3e\u0c30\u0c02",
    "see also": "\u0c07\u0c35\u0c3f \u0c15\u0c42\u0c21\u0c3e \u0c1a\u0c42\u0c21\u0c02\u0c21\u0c3f",
}

WEBARCHIVE_LABEL = "\u0c06\u0c30\u0c4d\u0c15\u0c48\u0c35\u0c4d \u0c1a\u0c47\u0c38\u0c3f\u0c28 \u0c15\u0c3e\u0c2a\u0c40"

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
    """{{convert|1000|-|1100|C|...}} -> '1000 - 1100 C' (keeps ranges)."""
    pos = _positional_only(params)
    if not pos:
        return ""
    tokens = []
    i = 0
    while i < len(pos) and (
        _looks_numeric(pos[i]) or pos[i].lower() in ("x", "\u00d7") or pos[i].lower() in _DASHES
    ):
        tokens.append(pos[i])
        i += 1
    if i < len(pos):
        tokens.append(pos[i])  # the unit
    return " ".join(tokens) if tokens else pos[-1]


def _format_val(params):
    """{{val|4|-|75|u=%}} -> '4-75 %' ; {{val|1.5|0.2}} -> '1.5 +/- 0.2'."""
    pos = _positional_only(params)
    named = _named_dict(params)
    if len(pos) >= 3 and pos[1] in _DASHES:
        main = f"{pos[0]}\u2013{pos[2]}"
    elif len(pos) >= 2:
        main = f"{pos[0]} \u00b1 {pos[1]}"
    elif pos:
        main = pos[0]
    else:
        main = ""
    if named.get("e"):
        main += f"\u00d710^{named['e']}"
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
    labels = ["\u00b0", "\u2032", "\u2033"]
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
        group = _clean_ref_name(named.get("group")) or default_group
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


_COLWIDTH_RE = re.compile(r"^\d+(?:\.\d+)?(?:em|px)$")


def _format_reflist(default_group=None):
    """{{reflist}} / {{notelist}} / {{notes}} -> <references />.

    {{reflist|refs=<ref name=a>..</ref> ...}} ("list-defined references") must
    become <references> with the definitions INSIDE it. Emitting the
    definitions next to <references /> (what this function used to do) turns
    each of them into an ordinary citation at that spot, so the References
    section rendered as bare "[2] [3] [5]" markers with nothing to read."""

    def fn(params):
        p = wu.Params(params)
        named = p.nonempty_named()
        group = _clean_ref_name(named.get("group")) or default_group
        group_attr = f' group="{group}"' if group else ""
        refs_val = named.get("refs") or named.get("notes")
        if refs_val:
            tag = f"<references{group_attr}>\n{refs_val.strip()}\n</references>"
            _REPORT.repairs["list_defined_refs"] += 1
        else:
            tag = f"<references{group_attr} />"
        width = named.get("colwidth") or next((v for v in p.pos if v and _COLWIDTH_RE.match(v)), "")
        count = next((v for v in p.pos if v and v.isdigit() and int(v) > 1), "")
        if width:
            return f'<div style="column-width:{width}">\n{tag}\n</div>'
        if count:
            return f'<div style="column-count:{count}">\n{tag}\n</div>'
        return tag
    return fn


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
    return label.strip().title() if label else "\u0c38\u0c2e\u0c3e\u0c1a\u0c3e\u0c30 \u0c2a\u0c46\u0c1f\u0c4d\u0c1f\u0c46"


_SKIP_INFOBOX_KEYS = ("image", "caption", "map", "logo", "alt", "photo", "flag", "signature", "footnotes",
                      "watchedfields", "verifiedrevid", "container_only")


_INFOBOX_IMAGE_KEY_RE = re.compile(r"^(?:image|imagefile|image_file|logo|map|photo)[lr]?\d*$")
_INFOBOX_SIZE_KEY_RE = re.compile(r"^(?:imagesize|image_size|image_width|upright)[lr]?\d*$")
_INFOBOX_CAPTION_KEY_RE = re.compile(
    r"^(?:caption|imagecaption|image_caption|imagealt|image_alt|imagename|alt)[lr]?\d*$")
_IMAGE_FILE_RE = re.compile(r"\.(?:svg|png|jpe?g|gif|tiff?|webp)\s*$", re.IGNORECASE)


def _key_suffix(k):
    """'imagefilel1' -> 'l1', 'imagefile' -> '' (pairs an image with its size/caption)."""
    return re.search(r"([lr]?\d*)$", k).group(1)


def _infobox_images(named_order):
    """[(file, size, caption)] for image parameters of a raw infobox/chembox.
    These used to be skipped, which lost the structure drawings and their
    captions."""
    imgs = []
    for k, v in named_order:
        if _INFOBOX_IMAGE_KEY_RE.match(k) and _IMAGE_FILE_RE.search(v) and "[[" not in v:
            n = _key_suffix(k)
            size = next((val for kk, val in named_order if _INFOBOX_SIZE_KEY_RE.match(kk) and _key_suffix(kk) == n), "")
            cap = next((val for kk, val in named_order if _INFOBOX_CAPTION_KEY_RE.match(kk) and _key_suffix(kk) == n), "")
            size = re.sub(r"[^\d]", "", size)
            imgs.append((re.sub(r"^(?:file|image):", "", v.strip(), flags=re.IGNORECASE).replace("_", " "), size, cap))
    return imgs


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
    images = _infobox_images(named_order)
    if not rows and not header and not images:
        return ""
    if header is None:
        header = _prettify_infobox_name(name_raw)
    out = ['{| class="wikitable"', f'! colspan="2" | {header}']
    for fname, size, cap in images:
        opts = f"frameless|{size or 250}px"
        out.append("|-")
        out.append(f'| colspan="2" style="text-align:center" | [[File:{fname}|{opts}' + (f"|{cap}" if cap else "") + "]]")
    for k, v in rows:
        out.append("|-")
        if v.lstrip().startswith(("{|", "*", "#", ":", ";")):
            # a nested table / list (e.g. {{Chembox Properties}} inside {{Chembox}}) must
            # start on its own line, otherwise "{|" is shown as text
            label = "" if re.match(r"^(section|container)\d*$", k) else f"'''{k}'''"
            out.append(f'| colspan="2" | {label}')
            out.append(v.strip())
        else:
            out.append(f"| '''{k}''' || {v}")
    out.append("|}")
    return "\n".join(out)


_JUNK_VALUES = {"yes", "no", "y", "n", "true", "false", "left", "right", "center"}


def _format_citation_kind(kind):
    """Citation templates -> one line of plain wikitext (cite_format.py keeps
    authors incl. vauthors, dates, titles, container, volume/issue/pages,
    publisher/place/edition, DOI/PMID/PMC/ISBN/ISSN/arXiv/..., URLs, archive
    and access dates; unknown parameters are appended, never dropped)."""

    def fn(params):
        p = wu.Params(params)
        named = p.nonempty_named()
        out = cite_format.format_citation(named, kind)
        if not named:
            # e.g. {{cite lpd|word}}: only positional arguments -> keep them
            out = " ".join(v for v in p.pos if v)
        return out
    return fn


# ============================================================
# Chemical formula templates: {{chem2|Fe2S2}}, {{chem|H|2|O}}, {{ce|...}}
# (the shared helpers _unwrap_ce / _latex_scripts are defined further down,
# in the mhchem section; they are only called at run time)
# ============================================================

_CHEM_DIGIT_RE = re.compile(r"(?<=[A-Za-z\)\]])(\d+)")
_REVERSIBLE_RE = re.compile(r"<\s*[-=]+\s*>")


def _format_chem2(params):
    """{{chem2|Fe2S2}} -> Fe<sub>2</sub>S<sub>2</sub>;
    {{chem2|SO4^{2-}}} -> SO<sub>4</sub><sup>2-</sup>."""
    pos = _positional_only(params)
    if not pos:
        return ""
    s = _unwrap_ce(pos[0])
    s = _REVERSIBLE_RE.sub(" \u21cc ", s)
    s = s.replace("->", " \u2192 ")
    s = _CHEM_DIGIT_RE.sub(lambda m: f"<sub>{m.group(1)}</sub>", s)
    return _clean_latex_text(s)


def _format_chem_old(params):
    """{{chem|H|2|O}} -> H<sub>2</sub>O (pure-digit pieces are subscripts)."""
    pos = _positional_only(params)
    return "".join(f"<sub>{p}</sub>" if p.isdigit() else p for p in pos)


_DISPATCH = None


def _build_dispatch():
    d = {}
    for name in DROP_ALWAYS:
        d[name] = lambda params: ""
    for name in CITATION_NAMES:
        d[name] = _format_citation_kind(name)
    d["reflist"] = _format_reflist(None)
    for name in ("notelist", "notelist-ua", "notelist-lr", "notelist-ur"):
        d[name] = _format_reflist("note")
    # {{notes|30em|notes=<efn calls...>}} -- a wrapper template some
    # articles use instead of {{notelist}}; the "notes=" parameter carries
    # the (already-resolved-by-then) <ref group="note"> definitions.
    d["notes"] = _format_reflist("note")
    for name in ("efn", "efn-ua", "efn-lr", "efn-ur"):
        d[name] = _format_ref_template("note")
    d["refn"] = _format_ref_template(None)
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
    d["snd"] = lambda params: " \u2013 "
    d["webarchive"] = _format_webarchive
    d["chem2"] = _format_chem2
    d["ce"] = _format_chem2
    d["chem"] = _format_chem_old
    for name, label in HATNOTE_LABELS.items():
        d[name] = _format_hatnote(label)
    # Handlers from template_handlers.py (isbn, sm, gene, meshname, anchor,
    # refbegin/refend, pdb, blockquote, sfn, multiple image, ...). They take
    # precedence over the older generic ones above.
    d.update(template_handlers.build_handlers())
    d["stack"] = lambda params: "\n".join(v for v in _positional_only(params) if v)
    return d


# Inline templates that are safe to close automatically when the source has
# an unclosed "{{name|..." in a table row (see _repair_unclosed_inline).
_INLINE_REPAIRABLE = {
    "chem2", "chem", "ce", "math", "mvar", "sub", "sup", "nowrap", "nobr", "sc", "sm",
    "small", "val", "convert", "cvt", "abbr", "lang", "overline", "frac",
}

_NAME_PREFIX_RE = re.compile(r"^(?:subst|safesubst|msgnw|msg|raw|template)\s*:\s*", re.IGNORECASE)


def _normalize_name(name_raw):
    name = re.sub(r"[_\s]+", " ", name_raw.strip())
    name = _NAME_PREFIX_RE.sub("", name)
    return name.strip().lower()


_REF_LIKE_RE = re.compile(r"<ref\b", re.IGNORECASE)
_ANY_REF_RE = re.compile(r"<ref\b[^>]*?/>|<ref\b[^>]*>.*?</ref>", re.IGNORECASE | re.DOTALL)


def _only_refs(s):
    """True if `s` contains <ref> tags and nothing else (besides whitespace)."""
    if not _REF_LIKE_RE.search(s):
        return False
    return not _ANY_REF_RE.sub("", s).strip()


# Named parameters that only control presentation / bookkeeping of a template
# and never carry article text. The fallback ignores them.
_PRESENTATION_KEYS = {
    "date", "bot", "small", "class", "style", "width", "height", "align", "float",
    "nocat", "cat", "lc", "uc", "link", "id", "name", "group", "format", "size",
    "color", "colour", "bgcolor", "border", "fix-attempted", "df", "mode", "ref",
    "reason", "talk", "section", "text-align", "valign", "colwidth", "cols", "indent",
    "clear", "nowrap", "hide", "collapse", "state", "sort", "sortkey", "access",
    "url-status", "archive-date", "access-date", "accessdate", "dead", "alt",
}


def _is_junk(v):
    v = (v or "").strip()
    return not v or v.lower() in _JUNK_VALUES


def _generic_fallback(params):
    """Last resort for a template with parameters but no handler: keep every
    meaningful value instead of guessing which one matters.

    * <ref> citations inside any parameter are always kept (never silently
      deleted -- a citation or footnote in an unknown wrapper such as
      {{notes|30em|notes=<ref group="note">..}} must survive);
    * all non-flag positional values are kept, in order (the old code kept
      only the LAST one and leaked things like "section" or "9" from
      {{more citations needed|section|date=..}} / {{As of|2009|9}} instead);
    * named values are kept unless the key is presentational (date, class,
      style, ...) or the value is a bare flag (yes/no/true/false/left/...).
    """
    p = wu.Params(params)
    refs = []
    texts = []
    for v in p.pos:
        if _is_junk(v):
            continue
        (refs if _only_refs(v) else texts).append(v)
    for k, v in p.nonempty_named().items():
        if _is_junk(v):
            continue
        if _REF_LIKE_RE.search(v):
            (refs if _only_refs(v) else texts).append(v)
        elif k not in _PRESENTATION_KEYS:
            texts.append(v)
    parts = texts + refs
    return " ".join(parts) if parts else ""


def _rescue_images(params):
    """Image links living inside the parameters of a template that is being
    dropped (e.g. {{owidslider|file=[[File:X.svg|thumb|caption]]}}) are kept:
    dropping the template is fine, losing its picture is not."""
    found = []
    for v in params:
        i = 0
        while True:
            i = v.find("[[", i)
            if i == -1:
                break
            end = wu.find_link_end(v, i)
            if end == -1:
                break
            if _FILE_PREFIX_RE.match(v[i:end]):
                found.append(v[i:end])
            i = end
    return "\n".join(found)


def _note_dropped(name, params):
    """Record a template that produced no output: metadata (fine) or text that
    a human should look at."""
    p = wu.Params(params)
    values = [v for v in p.pos if not _is_junk(v)]
    values += [v for k, v in p.nonempty_named().items()
               if k not in _PRESENTATION_KEYS and not _is_junk(v)]
    if values and name not in template_handlers.META_DROP and name not in DROP_ALWAYS:
        _REPORT.dropped_content.append((name, " | ".join(values)[:200]))
    else:
        _REPORT.dropped_meta[name] += 1


# Parser functions that exist on SciWiki (core + ParserFunctions extension).
_NATIVE_PARSER_FUNCTIONS = (
    "#if", "#ifeq", "#ifexpr", "#ifexist", "#iferror", "#switch", "#expr", "#time",
    "#timel", "#rel2abs", "#titleparts", "#tag", "#language", "#special", "#formatdate",
    "#dateformat", "#urlencode",
)


def _parser_function(raw_inner):
    """{{#if:...}}, {{DEFAULTSORT:..}}, {{lc:..}} ... are native on SciWiki
    (ParserFunctions installed): keep them, but resolve the templates inside.
    {{#invoke:Module|..}} calls Wikipedia Lua modules that do not exist on
    SciWiki and would print "Script error", so they are dropped and reported."""
    head = raw_inner.strip().split(":", 1)[0].strip().lower()
    if head == "#tag" and re.match(r"\s*#tag\s*:\s*ref\s*(?:\||$)", raw_inner, re.IGNORECASE):
        # {{#tag:ref|text|name=x|group=y}} is just a <ref>; turn it into one so
        # the reference repair/numbering logic sees it
        parts = _split_top_level(raw_inner, "|")
        p = wu.Params([_resolve_templates(x) for x in parts[1:]])
        attrs = "".join(
            f' {k}="{_clean_ref_name(v)}"' for k, v in p.nonempty_named().items()
            if k in ("name", "group") and _clean_ref_name(v)
        )
        body = p.pos[0] if p.pos else ""
        _REPORT.repairs["tag_ref_converted"] += 1
        return f"<ref{attrs}>{body}</ref>" if body else (f"<ref{attrs} />" if attrs else "")
    if head.startswith("#") and head not in _NATIVE_PARSER_FUNCTIONS:
        _REPORT.dropped_meta[("module call " if head == "#invoke" else "parser function ") + raw_inner.strip()[:50]] += 1
        return ""
    # {{!}} inside a kept parser function must stay {{!}}: resolving it to "|" would add
    # an argument ({{#if:1|x{{!}}y|z}} -> 3 arguments instead of 2)
    guarded = re.sub(r"\{\{\s*!\s*\}\}", "\x00PIPE\x00", raw_inner)
    return "{{" + _resolve_templates(guarded).replace("\x00PIPE\x00", "{{!}}") + "}}"


def _render_template(raw_inner):
    global _DISPATCH
    if _DISPATCH is None:
        _DISPATCH = _build_dispatch()

    parts = _split_top_level(raw_inner, "|")
    name_raw = parts[0].strip()
    params_raw = parts[1:]

    first_segment = name_raw.split(":", 1)[0].strip().lower()
    if name_raw.startswith("#") or first_segment in MAGIC_WORDS:
        return _parser_function(raw_inner)

    if name_raw == "!":
        return "|"
    if name_raw == "!!":
        return "||"
    if name_raw == "=":
        return "="
    if name_raw.startswith(":"):  # {{:Page}} transclusion: not available
        _REPORT.dropped_meta["transclusion " + name_raw] += 1
        return ""

    name = _normalize_name(name_raw)

    if name.startswith(DROP_PREFIXES):
        _REPORT.dropped_meta[name] += 1
        return ""

    resolved_params = [_resolve_templates(p) for p in params_raw]

    if name.startswith(("infobox", "chembox", "drugbox", "taxobox", "speciesbox")):
        return _format_infobox(name_raw, resolved_params)

    handler = _DISPATCH.get(name)
    if handler is None and name.startswith(("cite ", "vcite ", "citation")):
        handler = _format_citation_kind(name)
    if handler is not None:
        result = handler(resolved_params)
        if not result.strip():
            result = _rescue_images(resolved_params)
            if result:
                _REPORT.repairs["image_rescued_from_dropped_template"] += 1
            else:
                _note_dropped(name, resolved_params)
        return result

    # ---- no handler ----
    if not any(p.strip() for p in resolved_params):
        # bare {{Name}}: navboxes, sidebars, hatnote boxes. Their content
        # lives in Wikipedia's Template namespace, not in this article.
        _REPORT.dropped_meta[name] += 1
        UNHANDLED[name] += 1
        return ""

    UNHANDLED[name] += 1
    result = _generic_fallback(resolved_params)
    if result.strip():
        _REPORT.unhandled[name] += 1

    if _only_refs(result):
        UNHANDLED_WITH_REFS[name] += 1
        if DROP_REF_ONLY_FALLBACKS:
            return ""
    if not result.strip():
        result = _rescue_images(resolved_params)
        if result:
            _REPORT.repairs["image_rescued_from_dropped_template"] += 1
        else:
            _note_dropped(name, resolved_params)

    return result


_TEMPLATE_OR_TAG_RE = re.compile(r"\{\{|<")


def _resolve_templates(text):
    """Replace every well-formed {{template}} by its rendering, bottom-up.
    Unmatched braces stay as literal text (see wikitext_utils)."""
    pairs = wu.pair_braces(text)
    out = []
    i = 0
    n = len(text)
    while i < n:
        m = _TEMPLATE_OR_TAG_RE.search(text, i)
        if not m:
            out.append(text[i:])
            break
        j = m.start()
        out.append(text[i:j])
        if text.startswith("{{", j):
            end = pairs.get(j)
            if end:
                out.append(_render_template(text[j + 2:end - 2]))
                i = end
            else:
                out.append("{{")
                i = j + 2
            continue
        # '<': opaque regions are copied untouched, anything else is plain text
        skip = wu._skip_opaque(text, j, n)
        if skip is not None:
            out.append(text[j:skip])
            i = skip
        else:
            out.append("<")
            i = j + 1
    return "".join(out)


_REFLIST_BODY_RE = re.compile(
    r"\{\{[^{}\n]*?\brefs\s*=((?:\s|<ref\b[^>]*?/>|<ref\b[^>]*>.*?</ref>)*)", re.IGNORECASE | re.DOTALL
)


def _repair_unclosed_inline(text):
    """A source article sometimes has an unclosed inline template, e.g.
    '| {{chem2|(CH3)2CHOH || [[isopropyl alcohol]]' in a table row. MediaWiki
    shows such text literally; we additionally close known inline templates at
    the end of their table cell/line so the formula is rendered and nothing
    after it is affected. Other unmatched '{{' are reported."""
    openers = wu.unmatched_openers(text)
    if not openers:
        return text
    inserts = []
    for p in openers:
        m = re.match(r"\{\{\s*([^|{}\n]+)", text[p:])
        name = _normalize_name(m.group(1)) if m else ""
        if name in ("reflist", "refs", "notelist", "notes"):
            # translation dropped the closing '}}' of {{reflist|refs=<ref ..>..</ref>}}:
            # close it after the contiguous block of reference definitions
            dm = _REFLIST_BODY_RE.match(text, p)
            if dm and dm.group(1).strip():
                inserts.append(dm.end())
                _REPORT.repairs["unclosed_reflist_closed"] += 1
                continue
        if name in _INLINE_REPAIRABLE:
            cands = [x for x in (text.find(" ||", p), text.find("\n", p)) if x != -1]
            if cands:
                inserts.append(min(cands))
                _REPORT.repairs["unclosed_inline_template_closed"] += 1
                continue
        line = text.count("\n", 0, p) + 1
        _REPORT.warnings.append(f"unclosed template '{{{{{name[:30]}' on line {line} left as literal text")
    for pos in sorted(inserts, reverse=True):
        text = text[:pos] + "}}" + text[pos:]
    return text


# ============================================================
# Images: [[File:...]] / [[Image:...]]
#
# KEEP_IMAGES = True  -> images are left alone (needs InstantCommons or
#                        uploaded files on SciWiki).
# KEEP_IMAGES = False -> images are removed (old behaviour); any <ref>
#                        tags living in a caption are rescued.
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
# <chem>...</chem> / <ce>...</ce> / <math chem>...</math> (mhchem)
# nuclear/chemical equations
#
# SciWiki does not have a working mhchem renderer, so tags like these show
# as raw, un-rendered LaTeX-chemistry syntax. This pass converts mhchem
# syntax into readable text/HTML:
#
#   isotopes      ^{252}_{98}Cf        ->  ²⁵²₉₈Cf   (Unicode digits)
#   arrows        ->[(n,\gamma)]       ->  →[(n,γ)]
#   reversible    <->  or  <=>         ->  ⇌
#   subscripts    Fd_{red}             ->  Fd<sub>red</sub>
#   superscripts  Fd_{ox}^{0}          ->  Fd<sub>ox</sub><sup>0</sup>
#   electrons     e-                   ->  e<sup>−</sup>
#   charges       Fd_{red}-            ->  Fd<sub>red</sub><sup>−</sup>
#                 Fd_{red}(2-)         ->  Fd<sub>red</sub><sup>2−</sup>
#
# Plain text between recognised tokens (coefficients, "+", etc.) is kept,
# and \ce{...} wrappers are unwrapped brace-depth-aware.
# ============================================================

_CHEM_TAG_RE = re.compile(r"<(chem|ce)>(.*?)</\1>", re.IGNORECASE | re.DOTALL)
_MATH_CHEM_TAG_RE = re.compile(r"<math\s+chem\b[^<>]*>(.*?)</math>", re.IGNORECASE | re.DOTALL)
_ISO_RE = re.compile(r"\^\{([^{}]+)\}_\{([^{}]+)\}([A-Za-z]{1,3})")
_ARROW_RE = re.compile(r"->(?:\[([^\[\]]*)\])?(?:\[([^\[\]]*)\])?")

_SUP_DIGITS = str.maketrans("0123456789", "\u2070\u00b9\u00b2\u00b3\u2074\u2075\u2076\u2077\u2078\u2079")
_SUB_DIGITS = str.maketrans("0123456789", "\u2080\u2081\u2082\u2083\u2084\u2085\u2086\u2087\u2088\u2089")

_MINUS = "\u2212"

_LATEX_MACROS = (
    # longest keys first so e.g. "\beta^-" is matched before bare "\beta"
    (r"\beta^-", "\u03b2\u207b"),
    (r"\beta^+", "\u03b2\u207a"),
    (r"\left(", "("),
    (r"\right)", ")"),
    (r"\left[", "["),
    (r"\right]", "]"),
    (r"\alpha", "\u03b1"),
    (r"\gamma", "\u03b3"),
    (r"\epsilon", "\u03b5"),
    (r"\lambda", "\u03bb"),
    (r"\mu", "\u03bc"),
    (r"\nu", "\u03bd"),
    (r"\beta", "\u03b2"),
    (r"\ast", "*"),
    (r"\quad", " "),
)

_EMPTY_BRACES_RE = re.compile(r"\{\}")
_LEFTOVER_MACRO_RE = re.compile(r"\\[a-zA-Z]+")
_MULTI_SPACE_RE = re.compile(r"[ \t]{2,}")

_SUB_BRACE_RE = re.compile(r"_\{([^{}]*)\}")
_SUP_BRACE_RE = re.compile(r"\^\{([^{}]*)\}")
_SUB_CHAR_RE = re.compile(r"_([A-Za-z0-9])")
_SUP_CHAR_RE = re.compile(r"\^(\d+[+\-]?|[+\-]|[A-Za-z])")
_ELECTRON_RE = re.compile(r"\be-(?![A-Za-z0-9])")
_CHARGE_PAREN_RE = re.compile(r"(</su[bp]>|[A-Za-z0-9\)])\((\d*)([+\-])\)")
_TRAILING_CHARGE_RE = re.compile(r"(</su[bp]>)([+\-])(?=\s|$|[,.;)])")


def _unwrap_ce(s):
    """Strip \\ce{...} wrappers, brace-depth aware (so nested {} from
    isotope notation, or a \\ce{} nested inside another \\ce{}, is handled
    correctly rather than matched naively)."""
    out = []
    i, n = 0, len(s)
    while i < n:
        if s[i:i + 4] == "\\ce{":
            depth = 1
            j = i + 4
            while j < n and depth > 0:
                if s[j] == "{":
                    depth += 1
                elif s[j] == "}":
                    depth -= 1
                j += 1
            inner = s[i + 4:j - 1]
            out.append(_unwrap_ce(inner))
            i = j
            continue
        out.append(s[i])
        i += 1
    return "".join(out)


def _latex_scripts(s):
    """mhchem sub/superscripts, electrons and charges -> HTML."""

    def sup(m):
        return "<sup>" + m.group(1).replace("-", _MINUS) + "</sup>"

    s = _SUB_BRACE_RE.sub(lambda m: f"<sub>{m.group(1)}</sub>", s)
    s = _SUP_BRACE_RE.sub(sup, s)
    s = _SUB_CHAR_RE.sub(lambda m: f"<sub>{m.group(1)}</sub>", s)
    s = _SUP_CHAR_RE.sub(sup, s)
    s = _ELECTRON_RE.sub(f"e<sup>{_MINUS}</sup>", s)
    s = _CHARGE_PAREN_RE.sub(
        lambda m: f"{m.group(1)}<sup>{m.group(2)}{m.group(3).replace('-', _MINUS)}</sup>", s
    )
    s = _TRAILING_CHARGE_RE.sub(
        lambda m: f"{m.group(1)}<sup>{m.group(2).replace('-', _MINUS)}</sup>", s
    )
    return s


def _clean_latex_text(s):
    """Translate known LaTeX macros/spacing commands and drop anything
    still unrecognised, once \\ce{} wrappers have already been unwrapped."""
    for macro, glyph in _LATEX_MACROS:
        s = s.replace(macro, glyph)
    s = s.replace("\\ ", " ")  # LaTeX escaped space
    s = _latex_scripts(s)
    s = _EMPTY_BRACES_RE.sub("", s)  # leftover {} grouping, e.g. {}^{254}...
    s = _LEFTOVER_MACRO_RE.sub("", s)  # any remaining unknown \command
    s = _MULTI_SPACE_RE.sub(" ", s)
    return s.strip()


def _format_chem_block(raw_inner):
    inner = _unwrap_ce(raw_inner)
    # Reversible arrows first, otherwise the "->" inside "<->" would be
    # picked up as a forward arrow.
    inner = _REVERSIBLE_RE.sub(" \u21cc ", inner)
    pieces = []
    pos, n = 0, len(inner)
    while pos < n:
        iso = _ISO_RE.search(inner, pos)
        arrow = _ARROW_RE.search(inner, pos)
        candidates = [m for m in (iso, arrow) if m]
        if not candidates:
            tail = _clean_latex_text(inner[pos:])
            if tail:
                pieces.append(tail)
            break
        nxt = min(candidates, key=lambda m: m.start())
        if nxt.start() > pos:
            between = _clean_latex_text(inner[pos:nxt.start()])
            if between:
                pieces.append(between)
        if nxt is iso:
            mass, z, sym = iso.group(1), iso.group(2), iso.group(3)
            pieces.append(f"{mass.translate(_SUP_DIGITS)}{z.translate(_SUB_DIGITS)}{sym}")
            pos = iso.end()
        else:
            top = _clean_latex_text(arrow.group(1) or "")
            bottom = _clean_latex_text(arrow.group(2) or "")
            label = ", ".join(x for x in (top, bottom) if x)
            pieces.append(f" \u2192[{label}] " if label else " \u2192 ")
            pos = arrow.end()
    result = _MULTI_SPACE_RE.sub(" ", " ".join(pieces)).strip()
    return result if result else raw_inner  # fail-safe: never return empty


# LaTeX that the plain-text conversion below cannot express. SciWiki's Math extension
# renders <chem>/<math chem> itself (verified), so such tags are left untouched.
_COMPLEX_LATEX_RE = re.compile(r"\\(?:frac|ln|ominus|mathrm|rm|underset|overset|text|sqrt|Delta|sum|int|cdot)\b")


def _neutralise_braces(s):
    """Literal { } | in converted text must not be parsed as template/table syntax."""
    return s.replace("{", "&#123;").replace("}", "&#125;")


def _strip_chem_tags(text):
    def repl_math_chem(m):
        if _COMPLEX_LATEX_RE.search(m.group(1)):
            return m.group(0)
        try:
            return _neutralise_braces(_format_chem_block(m.group(1)))
        except Exception:
            return m.group(0)  # fail-safe: keep the original tag (the wiki renders it)

    def repl_chem(m):
        if _COMPLEX_LATEX_RE.search(m.group(2)):
            return m.group(0)
        try:
            return _neutralise_braces(_format_chem_block(m.group(2)))
        except Exception:
            return m.group(0)

    text = _MATH_CHEM_TAG_RE.sub(repl_math_chem, text)
    text = _CHEM_TAG_RE.sub(repl_chem, text)
    return text


# ============================================================

_INDIC_DIGIT_BLOCKS = [
    "\u09e6\u09e7\u09e8\u09e9\u09ea\u09eb\u09ec\u09ed\u09ee\u09ef",  # Bengali
    "\u0966\u0967\u0968\u0969\u096a\u096b\u096c\u096d\u096e\u096f",  # Devanagari
    "\u0a66\u0a67\u0a68\u0a69\u0a6a\u0a6b\u0a6c\u0a6d\u0a6e\u0a6f",  # Gurmukhi
    "\u0ae6\u0ae7\u0ae8\u0ae9\u0aea\u0aeb\u0aec\u0aed\u0aee\u0aef",  # Gujarati
    "\u0b66\u0b67\u0b68\u0b69\u0b6a\u0b6b\u0b6c\u0b6d\u0b6e\u0b6f",  # Oriya
    "\u0c66\u0c67\u0c68\u0c69\u0c6a\u0c6b\u0c6c\u0c6d\u0c6e\u0c6f",  # Telugu
    "\u0ce6\u0ce7\u0ce8\u0ce9\u0cea\u0ceb\u0cec\u0ced\u0cee\u0cef",  # Kannada
    "\u0d66\u0d67\u0d68\u0d69\u0d6a\u0d6b\u0d6c\u0d6d\u0d6e\u0d6f",  # Malayalam
    "\u0be6\u0be7\u0be8\u0be9\u0bea\u0beb\u0bec\u0bed\u0bee\u0bef",  # Tamil
]
_INDIC_DIGITS = str.maketrans(
    "".join(_INDIC_DIGIT_BLOCKS),
    "0123456789" * len(_INDIC_DIGIT_BLOCKS),
)

# `name` may be ANY attribute of the tag (the sanitizer itself emits
# <ref group="note" name="x">), so it is found with a look-ahead instead of
# being required to come first.
_NAME_LOOKAHEAD = r'(?=[^>]*?\bname\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s"\'/>]+)))'
_FULL_REF_RE = re.compile(
    r'<ref\b' + _NAME_LOOKAHEAD + r'[^>]*(?<!/)>(.*?)</ref>',
    re.IGNORECASE | re.DOTALL,
)
_SELF_REF_RE = re.compile(
    r'<ref\b' + _NAME_LOOKAHEAD + r'[^>]*/\s*>',
    re.IGNORECASE,
)
_NAME_ATTR_RE = re.compile(r'(\bname\s*=\s*)(?:"[^"]*"|\'[^\']*\'|[^\s"\'/>]+)', re.IGNORECASE)


def _ref_name_of(m):
    """The (possibly empty) name of a matched <ref name=..>; never None."""
    return m.group(1) or m.group(2) or m.group(3) or ""


def _rename_ref(tag, new_name):
    """Same tag (all other attributes kept) with a different name."""
    return _NAME_ATTR_RE.sub(lambda m: f'{m.group(1)}"{new_name}"', tag, count=1)


def _open_tag_of(m):
    """The opening '<ref ...>' of a _FULL_REF_RE match."""
    return m.group(0)[:m.start(4) - m.start(0)]


def _self_closed(open_tag):
    return re.sub(r"\s*>$", " />", open_tag)


def _collapse_selfclose_then_close(text):
    """'<ref name=X /></ref>' is a translation artefact ONLY when that </ref> has
    no open <ref> to close. In '{{efn|note<ref name=x/>}}' -> '<ref group=note>
    note<ref name=x /></ref>' the </ref> belongs to the outer note and must
    stay (removing it made the following sentences part of the footnote)."""
    stack = 0
    drops = []
    prev_self_end = None
    for tok in _REF_TOKEN_RE.finditer(text):
        is_close = tok.group(1) == "/"
        is_self = tok.group(3) == "/" and not is_close
        if is_self:
            prev_self_end = tok.end() if stack == 0 and re.search(r"\bname\s*=", tok.group(2) or "") else None
            continue
        if is_close:
            if stack == 0:
                if prev_self_end is not None and not text[prev_self_end:tok.start()].strip():
                    drops.append((tok.start(), tok.end()))
            else:
                stack -= 1
        else:
            stack += 1
        prev_self_end = None
    for s, e in reversed(drops):
        text = text[:s] + text[e:]
    return text


def _norm_ref_name(name):
    return name.translate(_INDIC_DIGITS)


def _content_ok(s):
    """True if a <ref>...</ref> body actually has visible content. A named
    ref definition with an empty/whitespace-only body (<ref name="X"></ref>)
    is what MediaWiki calls out as 'Invalid <ref> tag; no text was provided
    for refs named X' -- it must NOT count as a valid definition."""
    return bool(s and s.strip())


def _repair_refs(text, raw_text=None):
    # Fix malformed named refs produced as: <ref name="X" /></ref>
    # Treat them as self-closing refs so the normal recovery logic can
    # recover their definitions from the raw English source.
    # name="" is no name at all (it used to crash the sanitizer)
    text = re.sub(r"(<ref\b[^>]*?)\s+name\s*=\s*(?:\"\"|'')", r"\1", text, flags=re.IGNORECASE)
    text = _collapse_selfclose_then_close(text)

    def defined_names(t):
        """Names with at least one full definition that has REAL content."""
        return {
            _ref_name_of(m) for m in _FULL_REF_RE.finditer(t)
            if _ref_name_of(m) and _content_ok(m.group(4))
        }

    # Step 1: repair digit-drifted self-closing refs against content-bearing definitions.
    defined = defined_names(text)
    defined_norm = {}
    for n in defined:
        defined_norm.setdefault(_norm_ref_name(n), n)

    def fix_digit_drift(m):
        n = _ref_name_of(m)
        if not n or n in defined:
            return m.group(0)
        target = defined_norm.get(_norm_ref_name(n))
        return _rename_ref(m.group(0), target) if target else m.group(0)

    text = _SELF_REF_RE.sub(fix_digit_drift, text)

    # Step 2: an EMPTY named definition can often be filled from a sibling
    # definition of the same name that DOES have content (translation
    # sometimes keeps the content on only one of several occurrences).
    defined = defined_names(text)

    def fill_empty_full_from_sibling(m):
        n = _ref_name_of(m)
        if _content_ok(m.group(4)):
            return m.group(0)
        if n and n in defined:
            return _self_closed(_open_tag_of(m))  # demote to a normal reuse
        return m.group(0)

    text = _FULL_REF_RE.sub(fill_empty_full_from_sibling, text)

    # Step 3: fill self-closing AND still-empty full refs from the raw English source.
    if raw_text:
        defined = defined_names(text)
        raw_by_name = {}
        raw_by_norm = {}
        for m in _FULL_REF_RE.finditer(raw_text):
            n = _ref_name_of(m)
            if not n or not _content_ok(m.group(4)):
                continue
            raw_by_name.setdefault(n, m.group(4))
            raw_by_norm.setdefault(_norm_ref_name(n), m.group(4))

        filled = set()

        def fill_self_from_raw(m):
            n = _ref_name_of(m)
            if not n or n in defined or n in filled:
                return m.group(0)
            content = raw_by_name.get(n) or raw_by_norm.get(_norm_ref_name(n))
            if content is None:
                return m.group(0)
            filled.add(n)
            return re.sub(r"\s*/\s*>$", ">", m.group(0)) + f"{content}</ref>"

        text = _SELF_REF_RE.sub(fill_self_from_raw, text)

        defined = defined_names(text)

        def fill_full_from_raw(m):
            n = _ref_name_of(m)
            if _content_ok(m.group(4)) or not n:
                return m.group(0)
            content = raw_by_name.get(n) or raw_by_norm.get(_norm_ref_name(n))
            if content is None:
                return m.group(0)
            return f"{_open_tag_of(m)}{content}</ref>"

        text = _FULL_REF_RE.sub(fill_full_from_raw, text)

    # Step 4: anything still unrecoverable (self-closing with no content-bearing
    # definition anywhere, OR a definition that is still empty) is dropped
    # entirely rather than left to throw a Cite error on the live page.
    defined = defined_names(text)

    def drop_unrecoverable_self(m):
        n = _ref_name_of(m)
        return m.group(0) if (not n or n in defined) else ""

    text = _SELF_REF_RE.sub(drop_unrecoverable_self, text)

    def drop_unrecoverable_full(m):
        n = _ref_name_of(m)
        if _content_ok(m.group(4)):
            return m.group(0)
        return "" if (n and n not in defined) else m.group(0)

    text = _FULL_REF_RE.sub(drop_unrecoverable_full, text)

    return text


# ============================================================
# Nested <ref>
#
# MediaWiki's Cite extension does NOT support a <ref> inside another <ref> (not even
# via {{#tag:ref}}): the page shows "Cite error: Closing </ref> missing for <ref>
# tag" (seen live on article 30869, where {{efn|text<ref>source</ref>}} produced
# one). The inner citation is therefore written inline, in parentheses, inside the
# outer footnote -- the bibliographic information is kept, only its separate
# number is lost. An inner reuse (<ref name=x />) is replaced by the text of the
# definition of x.
# ============================================================

_REF_SELF_TAG_RE = re.compile(r"<ref\b[^<>]*?/\s*>", re.IGNORECASE)
_REF_OPEN_ONLY_RE = re.compile(r"<ref\b[^<>]*?(?<!/)>", re.IGNORECASE)


def _flatten_refs_in(body, defs):
    """Inline every <ref> found inside `body` (the body of an outer ref)."""
    out = []
    i = 0
    while True:
        m_open = _REF_OPEN_ONLY_RE.search(body, i)
        m_self = _REF_SELF_TAG_RE.search(body, i)
        cands = [m for m in (m_open, m_self) if m]
        if not cands:
            out.append(body[i:])
            break
        m = min(cands, key=lambda x: x.start())
        out.append(body[i:m.start()])
        _REPORT.repairs["nested_ref_flattened"] += 1
        if m is m_self:                      # inner reuse <ref name=x />
            sm = _SELF_REF_RE.match(m.group(0))
            inner = defs.get(_ref_name_of(sm) if sm else "", "")
            out.append(f" ({_flatten_refs_in(inner, defs).strip()})" if inner.strip() else "")
            i = m.end()
            continue
        close = wu._find_ref_close(body, m.end(), len(body))
        if close is None:
            out.append(body[m.end():])
            break
        inner = _flatten_refs_in(body[m.end():close[0]], defs).strip()
        out.append(f" ({inner})" if inner else "")
        i = close[1]
    return "".join(out)


def _flatten_nested_refs(text):
    defs = {}
    for m in _FULL_REF_RE.finditer(text):
        n = _ref_name_of(m)
        if n and _content_ok(m.group(4)) and "<ref" not in m.group(4).lower():
            defs.setdefault(n, m.group(4))
    out = []
    i = 0
    while True:
        m = _REF_OPEN_ONLY_RE.search(text, i)
        if not m:
            out.append(text[i:])
            break
        close = wu._find_ref_close(text, m.end(), len(text))
        if close is None:
            out.append(text[i:m.end()])
            i = m.end()
            continue
        body = text[m.end():close[0]]
        if re.search(r"<ref\b", body, re.IGNORECASE):
            body = _flatten_refs_in(body, defs)
        out.append(text[i:m.end()] + body + text[close[0]:close[1]])
        i = close[1]
    return "".join(out)


# ============================================================
# Missing <references /> / <references group="X" /> repair
#
# If {{reflist}}, {{notelist}}, or a group-specific reflist gets lost or
# mistranslated, every <ref>/<ref group="X"> on the page still renders as a
# numbered footnote marker, but the page shows "Cite error: <ref> tags exist
# for a group named X, but no corresponding <references group="X"/> tag was
# found" (or the same error for the default group). This pass makes sure a
# matching <references /> tag always exists, regardless of why the original
# one went missing.
# ============================================================

_REF_OPEN_RE = re.compile(r"<ref\b([^<>]*)(?<!/)>", re.IGNORECASE)
_REF_SELF_ANY_RE = re.compile(r"<ref\b([^<>]*)/\s*>", re.IGNORECASE)
_REF_GROUP_ATTR_RE = re.compile(r'\bgroup\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s"\'/>]+))', re.IGNORECASE)
_REFERENCES_TAG_RE = re.compile(r"<references\b([^<>]*)/?>", re.IGNORECASE)


def _group_of(attrs):
    m = _REF_GROUP_ATTR_RE.search(attrs)
    if not m:
        return None
    return (m.group(1) or m.group(2) or m.group(3) or "").strip() or None


def _ensure_reference_lists(text):
    used_groups = set()
    for rx in (_REF_OPEN_RE, _REF_SELF_ANY_RE):
        for m in rx.finditer(text):
            used_groups.add(_group_of(m.group(1)))  # None = default group

    present_groups = set()
    for m in _REFERENCES_TAG_RE.finditer(text):
        present_groups.add(_group_of(m.group(1)))  # None = default group

    missing = used_groups - present_groups
    if not missing:
        return text

    additions = []
    for g in sorted((g for g in missing if g), key=str):
        additions.append(f'<references group="{g}" />')
    if None in missing:
        additions.append("<references />")

    insertion = "\n" + "\n".join(additions) + "\n"

    cat_match = re.search(r"\[\[\s*category\s*:", text, re.IGNORECASE)
    if cat_match:
        return text[:cat_match.start()] + insertion + text[cat_match.start():]
    return text.rstrip("\n") + "\n" + insertion


# ============================================================
# <ref> structure repair
#
# Fixes the two Cite errors:
#   "Closing </ref> missing for <ref> tag"
#   "Invalid <ref> tag; refs with no name must have content"
# ============================================================

_REF_TOKEN_RE = re.compile(r"<\s*(/?)\s*ref\b([^<>]*?)(/?)\s*>", re.IGNORECASE)
_EMPTY_UNNAMED_REF_RE = re.compile(
    r"<ref\b(?![^<>]*\bname\s*=)[^<>]*(?<!/)>\s*</ref\s*>", re.IGNORECASE
)
_UNNAMED_SELF_REF_RE = re.compile(
    r"<ref\b(?![^<>]*\bname\s*=)[^<>]*/\s*>", re.IGNORECASE
)


def _fix_refs(text):
    """Balance <ref>/</ref> tokens using a STACK, not a flat model. MediaWiki's
    Cite extension allows a <ref> nested inside another <ref> (a footnote
    that itself cites a source, e.g. group="note" wrapping an inline
    citation) -- a flat "one open at a time" walker misreads the inner
    <ref> as a sibling and force-closes the outer one early, silently
    truncating a perfectly valid definition down to empty content. A stack
    handles genuine nesting correctly and still repairs truly unclosed tags
    (translation dropped a </ref>) by force-closing whatever is left open."""

    # 1. Unnamed refs with no content are always invalid -> remove.
    text = _EMPTY_UNNAMED_REF_RE.sub("", text)
    text = _UNNAMED_SELF_REF_RE.sub("", text)

    # 2. Walk every <ref ...>, </ref>, <ref ... /> token with a stack.
    tokens = list(_REF_TOKEN_RE.finditer(text))
    edits = []  # (pos, pos, replacement) -- insertions/deletions
    stack = []  # open (unclosed) <ref ...> tokens, most recent last

    def close_pos(tok, limit):
        # Prefer the end of the current paragraph (blank line) so a closing
        # tag inserted for a genuinely-unclosed ref doesn't get placed in
        # the middle of unrelated following text; fall back to next line.
        para = text.find("\n\n", tok.end())
        nl = text.find("\n", tok.end())
        candidates = [x for x in (para, nl) if x != -1]
        end = min(candidates) if candidates else len(text)
        return min(end, limit)

    for tok in tokens:
        is_close = tok.group(1) == "/"
        is_self = tok.group(3) == "/" and not is_close
        if is_self:
            continue
        if is_close:
            if stack:
                stack.pop()
            else:
                edits.append((tok.start(), tok.end(), ""))  # stray </ref>
        else:
            stack.append(tok)

    # Anything still open at the end of the text was never closed -> repair.
    for tok in stack:
        p = close_pos(tok, len(text))
        edits.append((p, p, "</ref>"))

    for s, e, rep in sorted(edits, key=lambda x: x[0], reverse=True):
        text = text[:s] + rep + text[e:]

    return text


_STRAY_FLAG_LINE_RE = re.compile(r"^[ \t]*(yes|no)[ \t]*$\n?", re.IGNORECASE | re.MULTILINE)
# Translation sometimes corrupts a <ref>...</ref> tag down to the bare word
# "ref" stuck onto the end of a sentence (e.g. "...240-257.ref True text").
# Nothing can recover the lost citation, but the visible garbage word can
# at least be removed rather than left sitting mid-sentence.
_STRAY_REF_WORD_RE = re.compile(r"([.\u0c00-\u0c7f0-9])\s*\bref\b(?=[\s.,;)\]]|$)")


def _remove_stray_lines(text):
    """Safety net: lines consisting only of 'yes'/'no' (template leftovers
    that were already baked into the translated text before sanitizing),
    plus a bare 'ref' word left over from a corrupted <ref> tag."""
    text = _STRAY_FLAG_LINE_RE.sub("", text)
    text = _STRAY_REF_WORD_RE.sub(r"\1", text)
    return text


def _join_orphan_refs(text):
    """A line that consists only of <ref> tags, directly under a text/list line,
    is a footnote that lost its sentence (the translator sometimes moves refs
    onto their own line). Left alone it renders as a stray "[n]" line, so it is
    appended to the previous line. <references> blocks are left untouched."""
    ref_re = re.compile(r"(?:<ref\b[^>]*/>|<ref\b[^>]*>.*?</ref>)+", re.IGNORECASE | re.DOTALL)
    lines = text.split("\n")
    out = []
    in_refs = False
    joined = 0
    for line in lines:
        s = line.strip()
        if re.match(r"<references\b[^>]*(?<!/)>\s*$", s, re.IGNORECASE):
            in_refs = True
        elif re.match(r"</references\s*>", s, re.IGNORECASE):
            in_refs = False
        if not in_refs and out and s.startswith("<ref") and ref_re.fullmatch(s):
            # refs that were attached to a heading ("== Title<ref>..</ref> ==") and
            # got moved to the line below it go back into the heading
            hm = re.match(r"^(\s*={2,6}\s*)(\S.*?)(\s*={2,6}\s*)$", out[-1])
            if hm:
                out[-1] = hm.group(1) + hm.group(2) + s + hm.group(3)
                joined += 1
                continue
        if (not in_refs and s.startswith("<ref") and ref_re.fullmatch(s) and out
                and out[-1].strip()
                and not re.match(r"^(={2,6}|\{\||\|\}|\||!|<div|</div|<gallery|</gallery|<references|\[\[(Category|File):)",
                                 out[-1].strip(), re.IGNORECASE)):
            out[-1] = out[-1].rstrip() + s
            joined += 1
            continue
        out.append(line)
    if joined:
        _REPORT.repairs["orphan_ref_lines_joined"] += joined
    return "\n".join(out)


def _collapse_blank_lines(text):
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip() + "\n"


# ============================================================
# Heading repair
#
# Two separate problems show up as "headings with no line under them" /
# "empty headings" on the live wiki:
#
# 1. A malformed heading marker. MediaWiki only recognizes "== Title =="
#    if the run of '=' on both sides matches and the line starts at column
#    0. Translation sometimes drifts this (an extra/missing '=' on one
#    side, a stray leading space, trailing punctuation after the closing
#    '=='). A malformed heading isn't a heading at all to the parser -- it
#    renders as a plain line of literal "==" characters with none of the
#    normal heading styling (including the horizontal rule under it).
#    This pass re-symmetrizes every heading-looking line.
#
# 2. A heading whose entire body was content we intentionally drop
#    (an infobox, an image, a template with no text equivalent) --
#    the heading itself survives with truly nothing underneath it,
#    which reads as broken on the page. This pass removes any heading
#    that is a genuine leaf (no subheadings) with an empty body.
# ============================================================

_HEADING_LINE_RE = re.compile(r"^[ \t]*(={2,6})\s*(.*?)\s*(={1,6})[ \t]*$")


def _normalize_headings(text):
    out = []
    for line in text.split("\n"):
        m = _HEADING_LINE_RE.match(line)
        if not m:
            out.append(line)
            continue
        left, title, right = m.groups()
        title = title.strip()
        if not title:
            out.append(line)  # not really a heading (e.g. a "====" divider); leave alone
            continue
        level = max(2, min(6, max(len(left), len(right))))
        eq = "=" * level
        out.append(f"{eq} {title} {eq}")
    return "\n".join(out)


def _heading_level(line):
    m = re.match(r"^(={2,6})\s+\S.*\S\s+\1$", line)
    return len(m.group(1)) if m else None


def _remove_empty_headings(text):
    lines = text.split("\n")
    changed = True
    while changed:
        changed = False
        heading_positions = [(i, _heading_level(l)) for i, l in enumerate(lines)]
        heading_positions = [(i, lvl) for i, lvl in heading_positions if lvl is not None]
        for k, (idx, lvl) in enumerate(heading_positions):
            if k + 1 < len(heading_positions):
                next_idx, next_lvl = heading_positions[k + 1]
            else:
                next_idx, next_lvl = len(lines), None
            has_child = next_lvl is not None and next_lvl > lvl
            if has_child:
                continue  # content lives in the subheading below; this one isn't empty
            if "<ref" in lines[idx]:
                continue  # a footnote attached to the heading is content
            body = "\n".join(lines[idx + 1:next_idx]).strip()
            if not body:
                del lines[idx]
                changed = True
                break
    return "\n".join(lines)


# ============================================================
# Repair of damage done by the TRANSLATION step (uses the raw English text)
#
# Observed in the real batch:
#   * [[Category:X]] came back as [[వర్గం:X]]. "వర్గం" is not a namespace on
#     SciWiki, so the page lost all categories and showed three plain links
#     to non-existent pages "వర్గం:...".
#   * Image links were rewritten: [[File:Gluten Sources.png|right|thumb|..]]
#     became [[File:Gluten sources.jpg|thumb|upright|..]] and five image links
#     that do not exist in the source were invented. A made-up file name
#     either shows nothing or -- worse -- shows an unrelated Commons picture.
# Categories and image targets are identifiers, not prose, so they are
# restored from the raw text.
# ============================================================

# The team's convention is Telugu category NAMES under the English "Category:"
# prefix (the translator does that), so existing categories are never
# overwritten. This only re-adds the raw (English) categories when the
# translation lost every one of them.
RESTORE_CATEGORIES_FROM_RAW = True

_CATEGORY_ALIASES = ("వర్గం", "వర్గము", "కేటగిరీ", "క్యాటగిరీ", "వర్గాలు")
_FILE_ALIASES = ("దస్త్రం", "దస్త్రము", "ఫైలు", "ఫైల్", "చిత్రం", "బొమ్మ", "బొమ్మలు")
_COLON = r"\s*[:：]\s*"
_CAT_ALIAS_RE = re.compile(r"\[\[\s*(?:" + "|".join(_CATEGORY_ALIASES) + r")" + _COLON)
_FILE_ALIAS_RE = re.compile(r"\[\[\s*(?:" + "|".join(_FILE_ALIASES) + r")" + _COLON)
_CATEGORY_LINK_RE = re.compile(r"\[\[\s*Category\s*:[^\]\[\n]*\]\][ \t]*\n?", re.IGNORECASE)


def _fix_namespaces(text):
    text, n1 = _CAT_ALIAS_RE.subn("[[Category:", text)
    text, n2 = _FILE_ALIAS_RE.subn("[[File:", text)
    if n1:
        _REPORT.repairs["category_prefix_restored"] += n1
    if n2:
        _REPORT.repairs["file_prefix_restored"] += n2
    return text


def _restore_categories(text, raw_text):
    raw_cats = [m.group(0).strip() for m in _CATEGORY_LINK_RE.finditer(raw_text)]
    if not raw_cats:
        return text
    have = _CATEGORY_LINK_RE.findall(text)
    if not have:
        _REPORT.repairs["categories_restored_from_raw"] += len(raw_cats)
        return text.rstrip("\n") + "\n\n" + "\n".join(raw_cats) + "\n"
    if len(have) < len(raw_cats):
        _REPORT.warnings.append(
            f"translation kept {len(have)} of {len(raw_cats)} categories; not guessing which are missing"
        )
    return text


# ------------------------------------------------------------
# Template NAMES translated by the translator ({{Hormones}} ->
# {{హార్మోన్లు}}, {{Portal bar}} -> {{పోర్టల్ బార్}}) no longer match any
# handler, so a navbox/portal template whose name is lost would leak its
# arguments into the page text. Template names are identifiers: restore them
# from the raw text by aligning the two sequences of template names.
# ------------------------------------------------------------

def _template_name_spans(text):
    """[(name_start, name_end, normalized_name)] for every matched {{...}},
    in document order."""
    out = []
    for start in sorted(wu.pair_braces(text)):
        m = re.match(r"\{\{\s*([^|{}\n]*?)\s*(?=[|}]|$)", text[start:start + 300])
        if not m:
            continue
        s = start + m.start(1)
        out.append((s, start + m.end(1), _normalize_name(m.group(1))))
    return out


def _restore_template_names(text, raw_text):
    import difflib
    tr = _template_name_spans(text)
    raw = _template_name_spans(raw_text)
    if not tr or not raw:
        return text
    sm = difflib.SequenceMatcher(None, [x[2] for x in raw], [x[2] for x in tr], autojunk=False)
    edits = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag != "replace" or (i2 - i1) != (j2 - j1):
            continue
        for k in range(i2 - i1):
            r_name = raw[i1 + k][2]
            t_start, t_end, t_name = tr[j1 + k]
            if r_name and not r_name.isascii():
                continue
            if t_name.isascii() or not r_name:
                continue  # only restore names the translator turned non-ASCII
            original = raw_text[raw[i1 + k][0]:raw[i1 + k][1]]
            edits.append((t_start, t_end, original))
    for s, e, new in sorted(edits, reverse=True):
        text = text[:s] + new + text[e:]
    if edits:
        _REPORT.repairs["template_name_restored_from_raw"] += len(edits)
    return text


_FILE_OPTION_RE = re.compile(
    r"^(?:thumb|thumbnail|frameless|frame|framed|right|left|center|centre|none|border|baseline|"
    r"sub|super|top|text-top|middle|bottom|text-bottom|upright(?:\s*=\s*[\d.]+)?|upright|"
    r"x?\d+(?:x\d+)?px|\d+x\d+px|alt\s*=.*|link\s*=.*|class\s*=.*|lang\s*=.*|page\s*=.*|"
    r"thumbtime\s*=.*|start\s*=.*|end\s*=.*)$",
    re.IGNORECASE | re.DOTALL,
)


_FILE_OPENER_RE = re.compile(r"\[\[\s*(?:File|Image)\s*:", re.IGNORECASE)
_FILE_PREFIX_FULL_RE = re.compile(
    r"\[\[\s*(?:File|Image)\s*:[^|\]\[\n<]*"
    r"(?:\|\s*(?:thumb|thumbnail|frameless|frame|framed|right|left|center|centre|none|border|baseline|"
    r"upright(?:\s*=\s*[\d.]+)?|x?\d+(?:x\d+)?px|alt\s*=[^|\]\n<]*|link\s*=[^|\]\n<]*)\s*(?=[|\]<\s]|$))*\|?",
    re.IGNORECASE,
)


def _remove_malformed_file_openers(text, raw_text=None):
    """The translator sometimes moves the protected prefix of an image link
    ('[[File:X.png|right|thumb|upright=1.30') into the middle of a paragraph
    and invents a second, complete link elsewhere. The stray opener has no
    closing ']]' of its own, so it swallows the following text (up to the next
    ']]') into an "image caption" and breaks the real links after it. Such an
    opener is detected (its link would cross a blank line, contain another
    image opener, or never close) and its prefix removed; the image itself is
    re-matched against the raw text afterwards."""
    removed = 0
    pos = 0
    # captions that legitimately contain blank lines in the SOURCE article
    # without the source we cannot tell a caption with paragraphs from corruption, so
    # the paragraph criterion is skipped (allow=None) rather than guessed
    allow = wu.multi_paragraph_file_names(raw_text) if raw_text else None
    while True:
        m = _FILE_OPENER_RE.search(text, pos)
        if not m:
            break
        p = m.start()
        if wu.file_link_is_malformed(text, p, allow):
            pm = _FILE_PREFIX_FULL_RE.match(text, p)
            q = pm.end() if pm else m.end()
            text = text[:p] + text[q:]
            removed += 1
            pos = p
        else:
            pos = wu.find_link_end(text, p)
    if removed:
        _REPORT.repairs["malformed_image_opener_removed"] += removed
    return text


def _file_links(text):
    """[(start, end, name, options, caption)] for every [[File:..]]/[[Image:..]]."""
    out = []
    i = 0
    while True:
        i = text.find("[[", i)
        if i == -1:
            return out
        end = wu.find_link_end(text, i)
        if end == -1:
            i += 2
            continue
        chunk = text[i:end]
        m = _FILE_PREFIX_RE.match(chunk)
        if m:
            inner = chunk[m.end():-2]
            parts = wu.split_params(inner)
            name = parts[0].strip()
            opts = []
            k = 1
            while k < len(parts) and _FILE_OPTION_RE.match(parts[k].strip()):
                opts.append(parts[k].strip())
                k += 1
            caption = "|".join(parts[k:])
            out.append((i, end, name, opts, caption))
            i = end
            continue
        i += 2


def _norm_file(name):
    return re.sub(r"[_\s]+", " ", name.strip()).lower()


def _compose_file(name, opts, caption):
    return "[[File:" + "|".join([name] + opts + ([caption] if caption != "" else [])) + "]]"


def _heading_offsets(text):
    return [m.start() for m in re.finditer(r"(?m)^={2,6}[^=\n].*$", text)]


def _after_leading_table(text):
    stripped = text.lstrip()
    lead = len(text) - len(stripped)
    if stripped.startswith("{|"):
        end = stripped.find("\n|}")
        if end != -1:
            return lead + end + 3
    return lead


_HANDLER_IMAGE_PREFIXES = ("ghs-pictogram-", "flag of ")


def _reconcile_images(text, raw_text):
    """Make the image links of the translated text agree with the raw text:
    restore file names/options, delete invented images, re-insert dropped ones
    (English caption, flagged) when the section can be identified."""
    raw_links = _file_links(raw_text)
    if not raw_links:
        # nothing to compare with; leave the translated links alone
        return text
    tr_links = _file_links(text)

    raw_unused = list(range(len(raw_links)))
    assign = {}  # translated index -> raw index

    # 1. exact file-name match, in order
    for ti, t in enumerate(tr_links):
        for ri in raw_unused:
            if _norm_file(raw_links[ri][2]) == _norm_file(t[2]):
                assign[ti] = ri
                raw_unused.remove(ri)
                break

    # 2. the rest: pair in order when the counts agree, else by name similarity
    left_t = [ti for ti in range(len(tr_links)) if ti not in assign]
    if left_t and raw_unused and len(left_t) == len(raw_unused):
        for ti, ri in zip(left_t, list(raw_unused)):
            assign[ti] = ri
        raw_unused = []
    else:
        import difflib
        for ti in left_t:
            best, score = None, 0.0
            for ri in raw_unused:
                s = difflib.SequenceMatcher(None, _norm_file(raw_links[ri][2]), _norm_file(tr_links[ti][2])).ratio()
                if s > score:
                    best, score = ri, s
            if best is not None and score >= 0.6:
                assign[ti] = best
                raw_unused.remove(best)

    # 3. rewrite translated links (from the end so offsets stay valid)
    edits = []
    raw_flat = re.sub(r"[_\s]+", " ", raw_text).lower()
    for ti, t in enumerate(tr_links):
        start, end, name, opts, caption = t
        if ti in assign:
            r = raw_links[assign[ti]]
            new = _compose_file(r[2], r[3], caption)
            if new != text[start:end]:
                edits.append((start, end, new))
                if _norm_file(r[2]) != _norm_file(name):
                    _REPORT.repairs["image_name_restored_from_raw"] += 1
        elif _norm_file(name) in raw_flat or _norm_file(name).startswith(_HANDLER_IMAGE_PREFIXES):
            # named in the source (e.g. in a template parameter), or drawn by a
            # template handler ({{GHS07}}, {{flag}}): not invented
            continue
        else:
            edits.append((start, end, ""))
            _REPORT.repairs["invented_image_removed"] += 1
            _REPORT.warnings.append(f"image link not in the source article was removed: {name[:60]}")
    for start, end, new in sorted(edits, key=lambda e: e[0], reverse=True):
        text = text[:start] + new + text[end:]

    # 4. images the translator dropped
    if raw_unused:
        raw_heads = _heading_offsets(raw_text)
        tr_heads = _heading_offsets(text)
        for ri in raw_unused:
            r = raw_links[ri]
            chunk = _compose_file(r[2], r[3], r[4])       # normalised "[[File:..]]" form
            if len(raw_heads) == len(tr_heads):
                sec = sum(1 for h in raw_heads if h < r[0])
                if sec == 0:
                    pos = _after_leading_table(text)
                else:
                    pos = text.find("\n", tr_heads[sec - 1])
                    pos = len(text) if pos == -1 else pos + 1
                text = text[:pos] + chunk + "\n" + text[pos:]
                tr_heads = _heading_offsets(text)
                _REPORT.repairs["dropped_image_reinserted"] += 1
                _REPORT.warnings.append(
                    f"image dropped by translation was re-inserted with its ENGLISH caption: {r[2][:60]}"
                )
            else:
                _REPORT.warnings.append(
                    f"image dropped by translation could not be re-inserted (section layout differs): {r[2][:60]}"
                )
    return text


# Links into Wikipedia's own project namespaces. They are red links on
# SciWiki; SciWiki has a "wikipedia:" interwiki prefix, so keep them working.
_PROJECT_LINK_RE = re.compile(
    r"\[\[\s*(Template|Wikipedia|WP|Help|Portal|Draft|Module|MediaWiki)\s*:\s*([^\]\[|\n]+?)\s*(\|[^\]\[\n]*)?\]\]",
    re.IGNORECASE,
)


def _link_project_namespaces(text):
    def repl(m):
        if m.group(1) == "wikipedia" and re.match(
                r"(?:Template|Wikipedia|WP|Help|Portal|Draft|Module|MediaWiki)\s*:", m.group(2), re.IGNORECASE):
            return m.group(0)       # already "[[wikipedia:Template:X]]" (our own output): idempotent
        ns = "Wikipedia" if m.group(1).lower() in ("wp", "wikipedia") else m.group(1).capitalize()
        label = m.group(3) or f"|{m.group(1)}:{m.group(2)}"
        _REPORT.repairs["project_namespace_link_to_interwiki"] += 1
        return f"[[wikipedia:{ns}:{m.group(2)}{label}]]"

    return _PROJECT_LINK_RE.sub(repl, text)


def _sanitize_core(text, raw_text, page_title):
    global _REPORT
    template_handlers.CONTEXT["page_title"] = page_title or ""

    text = wu.strip_comments(text)
    raw_clean = wu.strip_comments(raw_text) if raw_text else None

    text = _fix_namespaces(text)
    text = _remove_malformed_file_openers(text, raw_clean)
    if raw_clean:
        text = _reconcile_images(text, raw_clean)
        text = _restore_template_names(text, raw_clean)
        if RESTORE_CATEGORIES_FROM_RAW:
            text = _restore_categories(text, raw_clean)

    text = _repair_unclosed_inline(text)
    text = _resolve_templates(text)
    text = _link_project_namespaces(text)

    resolved_raw = None
    if raw_clean:
        # The raw text is only used to recover <ref> bodies; resolving it must
        # not pollute this article's report.
        saved, _REPORT = _REPORT, SanitizeReport()
        try:
            resolved_raw = _resolve_templates(_repair_unclosed_inline(raw_clean))
        finally:
            _REPORT = saved

    text = _fix_refs(text)
    text = _repair_refs(text, resolved_raw)
    if not KEEP_IMAGES:
        text = _strip_images(text)
    text = _strip_chem_tags(text)
    text = _fix_refs(text)
    text = _flatten_nested_refs(text)
    text = _join_orphan_refs(text)
    text = _ensure_reference_lists(text)
    text = _normalize_headings(text)
    text = _remove_stray_lines(text)
    text = _collapse_blank_lines(text)
    text = _remove_empty_headings(text)
    text = _collapse_blank_lines(text)
    return text


def sanitize_with_report(text, raw_text=None, page_title=None):
    """Convert translated Wikipedia wikitext into SciWiki-compatible markup.

    Returns (clean_text, SanitizeReport).

    `raw_text`   the original English wikitext of the same article. Used to
                 recover <ref> bodies, category links and image links that the
                 translation dropped or rewrote.
    `page_title` English article title; only needed by {{Wikiquote}}-style
                 sister-project templates that default to the page name.

    Order matters: namespace/image/category repair first, then templates
    (turns {{refn}}/{{efn}}/{{reflist|refs=}} into <ref>/<references>), then
    ref structure/content repair, then mhchem equations, then any missing
    <references> tag, then heading repair, then blank-line cleanup.
    """
    global _REPORT
    _REPORT = SanitizeReport()
    out = _sanitize_core(text, raw_text, page_title)
    return out, _REPORT


def sanitize_for_sciwiki(text, raw_text=None, page_title=None):
    """Backwards compatible wrapper: returns only the cleaned text."""
    return sanitize_with_report(text, raw_text=raw_text, page_title=page_title)[0]


def content_retention(before, after):
    """How much of the translated text survived the sanitizer.

    Returns {"chars": len(after)/len(before), "letters": share of the
    non-ASCII letters (the translated prose) that is still present}. A guard
    against silent content loss: the old sanitizer turned a 190,303-character
    article into 26,695 characters and nothing noticed. Page metadata such as
    {{Short description}} is dropped on purpose, so a ratio slightly below 1
    is normal; a ratio below ~0.85 is not."""
    def letters(s):
        return sum(1 for ch in s if ord(ch) > 127 and ch.isalpha())

    lb, la = letters(before), letters(after)
    return {
        "chars": len(after) / max(len(before), 1),
        "letters": (la / lb) if lb else 1.0,
    }