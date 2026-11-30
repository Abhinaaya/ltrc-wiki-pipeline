"""
template_handlers.py

Handlers for Wikipedia templates that do not exist on SciWiki. Each handler
receives the template's (already template-resolved) parameters as a list of
raw "name=value" / positional strings and returns plain wikitext/HTML that
renders on a stock MediaWiki 1.43 (no template, module or CSS from Wikipedia
needed).

Semantics were checked against en.wikipedia's own expansion of each template
(action=expandtemplates); the output is the same information rendered with
inline styles / links instead of Wikipedia-only CSS classes.

Handlers that return "" are listed in META_DROP when the template is pure
maintenance/navigation metadata (e.g. {{dead link}}, navboxes) so the
sanitizer can report them as "intentionally dropped" instead of "content
lost".

Language note: the few human-readable phrases that must be generated here
(e.g. "as of", "circa") live in LABELS and are Telugu, matching
config.TARGET_LANGUAGE. Change LABELS for another target language.
"""

import re

from wikitext_utils import Params
from cite_format import isbn_link, format_citation, _ident, _link, _url

# --------------------------------------------------------------------------
# Language-dependent phrases (Telugu)
# --------------------------------------------------------------------------

LABELS = {
    "as_of_suffix": "నాటికి",
    "since": "నుండి",
    "circa": "సుమారు",
    "months": [
        "జనవరి", "ఫిబ్రవరి", "మార్చి", "ఏప్రిల్", "మే", "జూన్",
        "జూలై", "ఆగస్టు", "సెప్టెంబరు", "అక్టోబరు", "నవంబరు", "డిసెంబరు",
    ],
    "distinguish": "{names} తో పొరబడకండి",   # "do not confuse with {names}"
    "see_also_category": "ఇవి కూడా చూడండి",  # "see also"
    "mesh_suffix": "U.S. నేషనల్ లైబ్రరీ ఆఫ్ మెడిసిన్ మెడికల్ సబ్జెక్ట్ హెడింగ్స్ (MeSH) లో",
    "pdbe_kb": "PDBe-KB లో UniProt: {uniprot} ({name}) కోసం PDB లో లభించే అన్ని నిర్మాణ సమాచారం యొక్క అవలోకనం",
    "clinical_trial": "క్లినికల్ ట్రయల్ సంఖ్య {nct}",
    "clinical_trial_at": "ClinicalTrials.gov లో",
    "romanized": "రోమనీకరణ",
    "lit": "అక్షరార్థం",
    "excerpt": "ఈ విభాగం ఈ వ్యాసం నుండి సంగ్రహం",
    "commons": "వికీమీడియా కామన్స్",
    "wikiquote": "వికీకోట్",
    "wiktionary": "విక్షనరీ",
    "wikisource": "వికీసోర్స్",
    "wikibooks": "వికీబుక్స్",
    "wikiversity": "వికీవర్సిటీ",
    "wikispecies": "వికీస్పీసీస్",
    "from": "నుండి",
    "no_data": "—",
}

# Page title of the article being sanitized; set by sanitize.py. Needed by
# sister-project templates that default to the page name ({{Wikiquote}}).
CONTEXT = {"page_title": ""}

# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

_ENGLISH_MONTHS = ["", "January", "February", "March", "April", "May", "June", "July",
                   "August", "September", "October", "November", "December"]


def _P(params):
    return Params(params)


def _wrap_style(content, style):
    return f'<span style="{style}">{content}</span>' if content else ""


def _span_id(name):
    name = name.strip()
    return f'<span id="{name.replace(chr(34), "&quot;")}"></span>' if name else ""


def _minus(s):
    return s.replace("-", "−") if re.match(r"^-\d", s.strip()) else s


# --------------------------------------------------------------------------
# Identifiers / external-database links
# --------------------------------------------------------------------------

def _isbn(params):
    p = _P(params)
    vals = [v for v in p.pos if v]
    if not vals:
        return ""
    return ", ".join(isbn_link(v) for v in vals)


def _simple_id(kind):
    def fn(params):
        p = _P(params)
        v = p.pos[0] if p.pos else ""
        return _ident(kind, v)
    return fn


def _gene(params):
    p = _P(params)
    sym = p.pos[0] if p.pos else ""
    if not sym:
        return ""
    url = f"https://www.genenames.org/tools/search/#!/genes?query={sym}"
    return f"''[{_url(url)} {sym}]''"


def _meshname(params):
    p = _P(params)
    term = p.pos[0] if p.pos else ""
    if not term:
        return ""
    shown = term.replace("+", " ")
    url = f"https://meshb.nlm.nih.gov/record/ui?name={term}"
    return f"[{_url(url)} {shown}] {LABELS['mesh_suffix']}"


def _pdb(params):
    p = _P(params)
    ids = [v for v in p.pos if v]
    if not ids:
        return ""
    return "PDB: " + ", ".join(f"[https://www.rcsb.org/structure/{i} {i}]" for i in ids)


def _pdbe_kb2(params):
    p = _P(params)
    uni = p.pos[0] if p.pos else ""
    name = p.pos[1] if len(p.pos) > 1 else ""
    if not uni:
        return ""
    link = f"''[https://www.ebi.ac.uk/pdbe/pdbe-kb/proteins/{uni} {uni}]''"
    return LABELS["pdbe_kb"].format(uniprot=link, name=name or uni)


def _ec_number(params):
    p = _P(params)
    v = p.pos[0].strip() if p.pos else ""
    return f"EC [https://enzyme.expasy.org/EC/{v} {v}]" if v else ""


def _enzexplorer(params):
    p = _P(params)
    v = p.pos[0].strip() if p.pos else ""
    return f"EC [https://www.enzyme-database.org/query.php?ec={v} {v}]" if v else ""


def _uniprot(params):
    p = _P(params)
    return " ".join(f"[https://www.uniprot.org/uniprot/{v} {v}]" for v in p.pos if v)


def _pfam(params):
    p = _P(params)
    v = p.pos[0] if p.pos else ""
    return f"Pfam [https://www.ebi.ac.uk/interpro/entry/pfam/{v} {v}]" if v else ""


def _atc(params):
    p = _P(params)
    code = "".join(p.pos[:2])
    return f"{code} ([https://www.whocc.no/atc_ddd_index/?code={code} WHO])" if code else ""


def _clinicaltrials(params):
    p = _P(params)
    nct = p.pos[0] if p.pos else ""
    title = p.pos[1] if len(p.pos) > 1 else ""
    if not nct:
        return ""
    s = LABELS["clinical_trial"].format(nct=f"''[https://www.clinicaltrials.gov/show/{nct} {nct}]''")
    if title:
        s += f" (“{title}”)"
    return f"{s} {LABELS['clinical_trial_at']}"


def _icsc(params):
    p = _P(params)
    v = p.pos[0] if p.pos else ""
    return (f"[https://chemicalsafety.ilo.org/dyn/icsc/showcard.display?p_lang=en&p_card_id={v}&p_version=2 "
            f"International Chemical Safety Card {v}]") if v else ""


def _pgch(params):
    p = _P(params)
    v = p.pos[0] if p.pos else ""
    return (f'NIOSH Pocket Guide to Chemical Hazards. [https://www.cdc.gov/niosh/npg/npgd{v}.html "#{v}"]. '
            f"National Institute for Occupational Safety and Health (NIOSH).") if v else ""


def _us_patent(params):
    p = _P(params)
    v = p.pos[0].strip() if p.pos else ""
    if not v:
        return ""
    digits = re.sub(r"[^0-9A-Za-z]", "", v)
    return f"[https://patents.google.com/patent/US{digits} U.S. patent {v}]"


def _google_books(params):
    p = _P(params)
    bid = p.pos[0] if p.pos else p.get("id")
    if not bid:
        return ""
    url = f"https://books.google.com/books?id={bid}"
    page = p.named.get("page") or ""
    if page:
        url += f"&pg=PA{page}"
    text = p.named.get("text") or ""
    plain = p.named.get("plainurl", "").lower() in ("yes", "y", "true", "1")
    if plain and not text:
        return url
    label = "Google Books"
    s = f"[{url} {label}]"
    if page:
        s += f", p. {page}"
    if text:
        s += f" “{text}”"
    return s


_H_PHRASE = {
    "h": "H", "p": "P",
}


def _hp_phrases(prefix):
    def fn(params):
        p = _P(params)
        codes = [v for v in p.pos if v]
        return ", ".join(f"{prefix}{c}" for c in codes)
    return fn


_GHS = {
    "ghs01": ("explos", "Explosive"), "ghs02": ("flamme", "Flammable"),
    "ghs03": ("rondflam", "Oxidizing"), "ghs04": ("bottle", "Gas under pressure"),
    "ghs05": ("acid", "Corrosive"), "ghs06": ("skull", "Toxic"),
    "ghs07": ("exclam", "Exclamation mark"), "ghs08": ("silhouette", "Health hazard"),
    "ghs09": ("pollu", "Environmental hazard"),
}


def _ghs(code):
    fname, desc = _GHS[code]
    return lambda params: f"[[File:GHS-pictogram-{fname}.svg|50px|{code.upper()}: {desc}]]"


def _orgsynth(params):
    p = _P(params)
    n = dict(p.nonempty_named())
    prep = n.get("prep", "")
    coll = n.get("collvol", "")
    out = {k: v for k, v in n.items() if k in ("title", "year", "volume", "pages", "doi")}
    for k, v in n.items():
        if re.match(r"^(last|first)\d*$", k):
            out[k] = v
    out["journal"] = "Organic Syntheses"
    if prep:
        out["url"] = f"https://www.orgsyn.org/demo.aspx?prep={prep}"
    s = format_citation(out, "cite journal").rstrip(".")
    if coll:
        pages = n.get("collvolpages", "")
        s += f"; Collected Volumes, vol. {coll}" + (f", p. {pages}" if pages else "")
    return s + "."


def _ullmann(params):
    p = _P(params)
    n = dict(p.nonempty_named())
    n.setdefault("encyclopedia", "Ullmann's Encyclopedia of Industrial Chemistry")
    n.setdefault("publisher", "Wiley-VCH")
    n.setdefault("place", "Weinheim")
    return format_citation(n, "cite encyclopedia")


def _goldbookref(params):
    p = _P(params)
    title = p.named.get("title", "")
    f = p.named.get("file", "")
    s = ("IUPAC, ''Compendium of Chemical Terminology'', 5th ed. (the “Gold Book”). Online version: ")
    if f:
        s += f"“[https://goldbook.iupac.org/terms/view/{f}.html {title or f}]”. "
        s += f"doi:[https://doi.org/10.1351/goldbook.{f} 10.1351/goldbook.{f}]"
    else:
        s += f"“{title}”"
    return s.rstrip()


# Citation "bundle" templates whose bibliographic data lives inside the
# Wikipedia template. Values below were copied from en.wikipedia's expansion
# of the template (not from memory).
_BUNDLES = {
    "greenwood&earnshaw2nd": ("Greenwood, Norman N.; Earnshaw, Alan (1997). ''Chemistry of the Elements'' (2nd ed.). "
                              "Butterworth-Heinemann. {pg}doi:[https://doi.org/10.1016/C2009-0-30414-6 10.1016/C2009-0-30414-6]. "
                              "[[Special:BookSources/978-0-08-037941-8|ISBN 978-0-08-037941-8]]."),
    "greenwood&earnshaw": ("Greenwood, Norman N.; Earnshaw, Alan (1997). ''Chemistry of the Elements'' (2nd ed.). "
                           "Butterworth-Heinemann. {pg}doi:[https://doi.org/10.1016/C2009-0-30414-6 10.1016/C2009-0-30414-6]. "
                           "[[Special:BookSources/978-0-08-037941-8|ISBN 978-0-08-037941-8]]."),
    "rubberbible86th": ("Lide, D. R., ed. (2005). ''CRC Handbook of Chemistry and Physics'' (86th ed.). "
                        "Boca Raton, Florida: CRC Press. {pg}[[Special:BookSources/0-8493-0486-5|ISBN 0-8493-0486-5]]."),
    "lehninger4th": ("Nelson, David L.; Cox, Michael M. (2005). ''Principles of Biochemistry'' (4th ed.). "
                     "New York: W. H. Freeman. {pg}[[Special:BookSources/0-7167-4339-6|ISBN 0-7167-4339-6]]."),
}


def _bundle(key):
    def fn(params):
        p = _P(params)
        page = p.named.get("page") or (p.pos[0] if p.pos else "")
        pages = p.named.get("pages") or ""
        pg = ""
        if pages:
            pg = f"pp. {pages}. "
        elif page:
            pg = f"p. {page}. "
        return _BUNDLES[key].format(pg=pg)
    return fn


def _sfn_name(args):
    # includes the parameter NAMES (p= / pp= / loc=): two footnotes with the same
    # name but different text would be a Cite error
    return "FOOTNOTE" + re.sub(r"[^0-9A-Za-z]", "", "".join(args))


def _short_cite(params, parenthesised=False):
    p = _P(params)
    pos = [v for v in p.pos if v]
    named = p.nonempty_named()
    year = None
    authors = list(pos)
    if authors and re.match(r"^(\d{4}[a-z]?|n\.d\.)$", authors[-1]):
        year = authors.pop()
    elif len(authors) >= 2 and re.match(r"^(\d{4}[a-z]?|n\.d\.)$", authors[min(len(authors) - 1, 4)]):
        idx = next(i for i, a in enumerate(authors) if re.match(r"^(\d{4}[a-z]?|n\.d\.)$", a))
        year = authors[idx]
        authors = authors[:idx]
    authors = authors[:4]
    if len(authors) == 1:
        names = authors[0]
    elif len(authors) == 2:
        names = f"{authors[0]} & {authors[1]}"
    else:
        names = ", ".join(authors[:-1]) + (f" & {authors[-1]}" if authors else "")
    head = " ".join(x for x in (names, year) if x)
    loc = ""
    if named.get("pp"):
        loc = f"pp. {named['pp']}"
    elif named.get("p"):
        loc = f"p. {named['p']}"
    elif named.get("page"):
        loc = f"p. {named['page']}"
    elif named.get("pages"):
        loc = f"pp. {named['pages']}"
    elif named.get("loc"):
        loc = named["loc"]
    elif named.get("at"):
        loc = named["at"]
    text = f"{head}, {loc}" if (head and loc) else (head or loc)
    return text, [*pos, *(f"{k}{v}" for k, v in named.items())]


def _sfn(params):
    """{{sfn|Smith|2000|p=5}} -> a real footnote. Repeats of the same call
    share one reference name (identical content is allowed by Cite)."""
    text, args = _short_cite(params)
    if not text:
        return ""
    return f'<ref name="{_sfn_name(args)}">{text}.</ref>'


def _harvnb(params):
    text, _ = _short_cite(params)
    return text


def _harv(params):
    text, _ = _short_cite(params)
    return f"({text})" if text else ""


# --------------------------------------------------------------------------
# Inline text formatting
# --------------------------------------------------------------------------

def _sm(params):
    p = _P(params)
    t = p.pos[0] if p.pos else ""
    return _wrap_style(t, "font-variant:small-caps") if t else ""


def _smallcaps_all(params):
    p = _P(params)
    t = p.pos[0] if p.pos else ""
    return _wrap_style(t, "font-variant:small-caps;text-transform:lowercase") if t else ""


def _anchor(params):
    p = _P(params)
    return "".join(_span_id(v) for v in p.pos if v)


def _prime(params):
    return "′"


def _double_prime(params):
    return "″"


def _co2(params):
    return "CO<sub>2</sub>"


def _power_of_ten(params):
    p = _P(params)
    v = p.pos[0] if p.pos else ""
    return f"10<sup>{_minus(v)}</sup>" if v else ""


def _e_notation(params):
    p = _P(params)
    v = p.pos[0] if p.pos else ""
    return f"×10<sup>{_minus(v)}</sup>" if v else ""


def _su(params):
    p = _P(params)
    sup = p.named.get("p", "")
    sub = p.named.get("b", "")
    if not sup and not sub:
        return ""
    return ('<span style="display:inline-block;vertical-align:-0.4em;line-height:1.2em;'
            f'font-size:80%;text-align:left"><sup>{sup}</sup><br /><sub>{sub}</sub></span>')


def _frac(params):
    p = _P(params)
    pos = [v for v in p.pos if v]
    if len(pos) == 1:
        return f"<sup>1</sup>⁄<sub>{pos[0]}</sub>"
    if len(pos) == 2:
        return f"<sup>{pos[0]}</sup>⁄<sub>{pos[1]}</sub>"
    if len(pos) >= 3:
        return f"{pos[0]}<sup>{pos[1]}</sup>⁄<sub>{pos[2]}</sub>"
    return ""


def _overline(params):
    p = _P(params)
    t = p.pos[0] if p.pos else ""
    return _wrap_style(t, "text-decoration:overline") if t else ""


def _abbr(params):
    p = _P(params)
    t = p.pos[0] if p.pos else ""
    d = p.pos[1] if len(p.pos) > 1 else ""
    if not t:
        return ""
    if not d:
        return t
    return f'<abbr title="{d.replace(chr(34), "&quot;")}">{t}</abbr>'


def _mvar(params):
    p = _P(params)
    t = p.pos[0] if p.pos else ""
    return f"''{t}''" if t else ""


def _math(params):
    p = _P(params)
    t = p.pos[0] if p.pos else ""
    if not t:
        return ""
    return f'<span style="white-space:nowrap">{t}</span>'


def _mono(params):
    p = _P(params)
    t = p.pos[0] if p.pos else ""
    return f"<code>{t}</code>" if t else ""


def _gloss(params):
    p = _P(params)
    t = p.pos[0] if p.pos else ""
    return f"‘{t}’" if t else ""


def _circa(params):
    p = _P(params)
    vals = [v for v in p.pos if v]
    joined = "–".join(vals)
    return f"{LABELS['circa']} {joined}" if vals else ""


def _as_of(params):
    p = _P(params)
    n = p.nonempty_named()
    alt = n.get("alt")
    if alt:
        return alt
    pos = [v for v in p.pos if v]
    year = pos[0] if pos else ""
    month = pos[1] if len(pos) > 1 else ""
    day = pos[2] if len(pos) > 2 else ""
    if not year:
        return ""
    if month.isdigit() and 1 <= int(month) <= 12:
        month = LABELS["months"][int(month) - 1]
    elif month:
        try:
            month = LABELS["months"][_ENGLISH_MONTHS.index(month.capitalize()) - 1]
        except ValueError:
            pass
    date = " ".join(x for x in (year, month, day) if x)
    suffix = LABELS["since"] if n.get("since") else LABELS["as_of_suffix"]
    return f"{date} {suffix}"


def _passthrough_first(params):
    p = _P(params)
    return p.pos[0] if p.pos else ""


def _passthrough_last(params):
    p = _P(params)
    vals = [v for v in p.pos if v]
    return vals[-1] if vals else ""


def _italic_last(params):
    t = _passthrough_last(params)
    return f"''{t}''" if t else ""


def _respell(params):
    p = _P(params)
    parts = []
    for v in p.pos:
        if not v:
            continue
        if v.isupper() and len(v) > 1:
            parts.append(f'<span style="font-size:90%">{v}</span>')
        else:
            parts.append(v)
    return f"''{'-'.join(parts)}''" if parts else ""


def _nowrap_char(ch):
    return lambda params: ch


def _spaces(params):
    p = _P(params)
    try:
        n = int(p.pos[0]) if p.pos and p.pos[0] else 1
    except ValueError:
        n = 1
    return "&nbsp;" * max(1, min(n, 20))


def _wikt_lang(params):
    p = _P(params)
    lang = p.pos[0] if p.pos else ""
    word = p.pos[1] if len(p.pos) > 1 else ""
    shown = p.pos[2] if len(p.pos) > 2 and p.pos[2] else word
    if not word:
        return ""
    return f'<span lang="{lang}">[https://en.wiktionary.org/wiki/{_url(word)} {shown}]</span>'


_LANG_FULL = {
    "grc": "Ancient Greek", "el": "Greek", "la": "Latin", "de": "German", "fr": "French",
    "es": "Spanish", "it": "Italian", "ru": "Russian", "ja": "Japanese", "zh": "Chinese",
    "ar": "Arabic", "he": "Hebrew", "sa": "Sanskrit", "hi": "Hindi", "fa": "Persian",
    "nl": "Dutch", "sv": "Swedish", "pt": "Portuguese", "pl": "Polish", "tr": "Turkish",
    "ko": "Korean", "mk": "Macedonian", "en": "English", "ang": "Old English", "enm": "Middle English",
    "fro": "Old French", "gmh": "Middle High German", "goh": "Old High German", "non": "Old Norse",
    "lat": "Latin", "ine": "Proto-Indo-European", "ine-pro": "Proto-Indo-European", "cs": "Czech",
}


def _langx(params):
    p = _P(params)
    lang = p.pos[0] if p.pos else ""
    text = p.pos[1] if len(p.pos) > 1 else ""
    translit = p.pos[2] if len(p.pos) > 2 else p.named.get("translit", "")
    gloss = p.pos[3] if len(p.pos) > 3 else p.named.get("gloss", "") or p.named.get("lit", "")
    if not text:
        return ""
    name = _LANG_FULL.get(lang.lower(), lang)
    out = f'{name}: <span lang="{lang}">{text}</span>'
    if translit:
        out += f", {LABELS['romanized']}: ''{translit}''"
    if gloss:
        out += f", {LABELS['lit']} ‘{gloss}’"
    return out


def _in_lang(params):
    p = _P(params)
    langs = [v for v in p.pos if v]
    if not langs:
        return ""
    names = [_LANG_FULL.get(l.lower(), l) for l in langs]
    return f"(in {' and '.join(names)})"


def _etymology(params):
    p = _P(params)
    pos = [v for v in p.pos if v]
    if len(pos) < 2:
        return ""
    lang = _LANG_FULL.get(pos[0].lower(), pos[0])
    s = f"from {lang} {pos[1]}"
    if len(pos) > 2:
        s += f" ‘{pos[2]}’"
    return s


def _section_link(params):
    p = _P(params)
    vals = [v for v in p.pos if v]
    if not vals:
        return ""
    first = vals[0]
    if "#" in first:
        page, _, sec = first.partition("#")
        sec = sec.replace("_", " ")
        return f"[[{page}#{sec}|{page} § {sec}]]"
    return f"[[{first}]]"


def _interlanguage(params):
    p = _P(params)
    pos = [v for v in p.pos if v]
    return pos[0] if pos else ""


def _annotated_link(params):
    p = _P(params)
    return f"[[{p.pos[0]}]]" if p.pos and p.pos[0] else ""


def _category_see_also(params):
    p = _P(params)
    cats = [v for v in p.pos if v]
    if not cats:
        return ""
    return f"''{LABELS['see_also_category']}: " + ", ".join(f"[[:Category:{c}]]" for c in cats) + "''"


def _sort(params):
    p = _P(params)
    return p.pos[1] if len(p.pos) > 1 else (p.pos[0] if p.pos else "")


def _flag(params):
    p = _P(params)
    c = p.pos[0] if p.pos else ""
    if not c:
        return ""
    if not c.isascii():
        # a translated country name would name a flag file that does not exist
        return c
    return f"[[File:Flag of {c}.svg|23x15px|border|link=]] {c}"


def _url_template(params):
    """{{URL|https://x.org|label}} -> [https://x.org label]"""
    p = _P(params)
    link = p.pos[0] if p.pos else ""
    label = p.pos[1] if len(p.pos) > 1 and p.pos[1] else link
    if not link:
        return ""
    if not re.match(r"^[a-z][a-z0-9+.-]*:|^//", link, re.I):
        link = "http://" + link
    return f"[{_url(link)} {_label_text(label)}]"


def _label_text(s):
    return (s or "").replace("[", "&#91;").replace("]", "&#93;")


def _tag_text(params):
    """Inline maintenance tags ({{clarify|text=foo}}, {{who|text=..}}) are dropped,
    but the text they wrap is article content and stays."""
    return _P(params).named.get("text", "")


def _na(params):
    p = _P(params)
    vals = [v for v in p.pos if v]
    return vals[0] if vals else LABELS["no_data"]


# --------------------------------------------------------------------------
# Block / layout templates
# --------------------------------------------------------------------------

def _quote_block(params):
    """{{blockquote|text|author|title|source}} and {{quote}}, {{cquote}}."""
    p = _P(params)
    n = p.named
    text = n.get("text") or n.get("quote") or (p.pos[0] if p.pos else "")
    author = n.get("author") or n.get("sign") or n.get("cite") or (p.pos[1] if len(p.pos) > 1 else "")
    title = n.get("title") or (p.pos[2] if len(p.pos) > 2 else "")
    source = n.get("source") or (p.pos[3] if len(p.pos) > 3 else "")
    character = n.get("character", "")
    if not text:
        return ""
    cite = ", ".join(x for x in (character, author, title, source) if x)
    out = f"<blockquote>\n{text}\n</blockquote>"
    if cite:
        out += f'\n<div style="padding-left:2.3em">— {cite}</div>'
    return out


def _poem_quote(params):
    p = _P(params)
    text = p.named.get("text") or (p.pos[0] if p.pos else "")
    return f"<blockquote><poem>\n{text}\n</poem></blockquote>" if text else ""


def _block_indent(params):
    p = _P(params)
    text = p.named.get("text") or (p.pos[0] if p.pos else "")
    return f'<div style="margin-left:1.6em">{text}</div>' if text else ""


def _refbegin(params):
    p = _P(params)
    arg = (p.pos[0] if p.pos else "") or p.named.get("colwidth", "")
    width = arg if re.match(r"^\d+(\.\d+)?em$", arg or "") else "30em"
    return f'\n<div style="font-size:90%;column-width:{width}">\n'


def _refend(params):
    return "\n</div>\n"


def _div_col(params):
    p = _P(params)
    arg = (p.pos[0] if p.pos else "") or p.named.get("colwidth", "")
    if re.match(r"^\d+$", arg or ""):
        return f'\n<div style="column-count:{arg}">\n'
    width = arg if re.match(r"^\d+(\.\d+)?em$", arg or "") else "30em"
    return f'\n<div style="column-width:{width}">\n'


def _div_col_end(params):
    return "\n</div>\n"


def _columns_list(params):
    p = _P(params)
    n = p.nonempty_named()
    width = n.get("colwidth") or (p.pos[0] if p.pos and re.match(r"^\d+(\.\d+)?em$", p.pos[0]) else "30em")
    body = "\n".join(v for v in p.pos if v and not re.match(r"^\d+(\.\d+)?em$", v))
    return f'\n<div style="column-width:{width}">\n{body}\n</div>\n'


def _clear(side):
    return lambda params: f'<div style="clear:{side};"></div>'


def _pb(params):
    # an HTML spacer, like the real template: a "\n\n" here would end an image
    # caption / table cell it is used in (real case: article 30836)
    return '<div style="margin-top:0.5em"></div>'


def _hlist(params):
    p = _P(params)
    return " · ".join(v for v in p.pos if v)


def _plainlist(params):
    p = _P(params)
    body = p.named.get("1") or "\n".join(v for v in p.pos if v)
    return f"\n{body}\n" if body else ""


def _html_list(tag, style=""):
    """Lists are emitted as HTML (like the real templates do), not as wikitext
    '* item' lines: the template is often used inside an image caption or a
    table cell, where newline-based wikitext lists break the surrounding
    markup."""

    def fn(params):
        p = _P(params)
        items = [v for v in p.pos if v]
        if not items:
            return ""
        attr = f' style="{style}"' if style else ""
        return f"<{tag}{attr}>" + "".join(f"<li>{i}</li>" for i in items) + f"</{tag}>"
    return fn


_bulleted_list = _html_list("ul")
_ordered_list = _html_list("ol")
_unbulleted_list = _html_list("ul", "list-style:none;margin:0;padding:0")


def _clade(params):
    """Phylogenetic tree -> nested '(a, b)' (Newick-like); keeps topology and
    all labels, no layout."""
    p = _P(params)
    leaves = []
    for i, v in enumerate(p.pos, start=1):
        if not v:
            continue
        lab = p.named.get(f"label{i}", "")
        leaves.append(f"{lab}: {v}" if lab else v)
    # also catch explicit numbered args beyond positional (handled by Params)
    if not leaves:
        return ""
    return "(" + ", ".join(leaves) + ")"


def _distinguish(params):
    p = _P(params)
    names = [v for v in p.pos if v]
    text = p.named.get("text", "")
    if not names and not text:
        return ""
    shown = text or ", ".join(f"[[{n}]]" if "[[" not in n else n for n in names)
    return f"''{LABELS['distinguish'].format(names=shown)}''"


def _em(params):
    p = _P(params)
    t = p.pos[0] if p.pos else ""
    return f"''{t}''" if t else ""


def _sic(params):
    p = _P(params)
    t = p.pos[0] if p.pos else ""
    return f"{t} [sic]" if t else "[sic]"


def _us_dollar(params):
    p = _P(params)
    t = p.pos[0] if p.pos else ""
    return f"US${t}" if t else ""


def _ipa(params):
    p = _P(params)
    vals = [v for v in p.pos if v]
    if len(vals) > 1 and re.match(r"^[a-z]{2,3}(-[A-Za-z]+)?$", vals[0]):
        vals = vals[1:]
    return "IPA: " + " ".join(vals) if vals else ""


def _youtube(params):
    p = _P(params)
    vid = p.pos[0] if p.pos else p.named.get("id", "")
    title = p.named.get("title") or (p.pos[1] if len(p.pos) > 1 else "") or "YouTube"
    return f"[https://www.youtube.com/watch?v={vid} {title}]" if vid else ""


def _omim(params):
    p = _P(params)
    v = p.pos[0] if p.pos else ""
    return f"OMIM [https://omim.org/entry/{v} {v}]" if v else ""


def _proteopedia(params):
    p = _P(params)
    v = p.pos[0] if p.pos else ""
    return f"Proteopedia: [https://proteopedia.org/wiki/index.php/{v} {v}]" if v else ""


def _hatnote(params):
    p = _P(params)
    t = p.pos[0] if p.pos else ""
    return f"''{t}''" if t else ""


def _excerpt(params):
    p = _P(params)
    page = p.pos[0] if p.pos else ""
    sec = p.pos[1] if len(p.pos) > 1 else ""
    if not page:
        return ""
    target = f"{page}#{sec}" if sec else page
    shown = f"{page} § {sec}" if sec else page
    return f"''{LABELS['excerpt']}: [[{target}|{shown}]]''"


def _multiref(params):
    p = _P(params)
    return "; ".join(v for v in p.pos if v)


# -- images ---------------------------------------------------------------

def _filename(v):
    v = v.strip()
    v = re.sub(r"^(file|image)\s*:", "", v, flags=re.IGNORECASE).strip()
    return v.replace("_", " ")


def _pipe_safe(s):
    """A gallery line is split at its first '|': escape pipes in the caption, but
    not inside [[a|b]] links (an escaped one would show as literal text)."""
    parts = re.split(r"(\[\[.*?\]\])", s or "")
    return "".join(p if p.startswith("[[") else p.replace("|", "&#124;") for p in parts).replace("\n", " ")


def _gallery_block(items, caption="", mode="packed", height="150px"):
    rows = []
    for name, cap in items:
        rows.append(f"File:{name}|{_pipe_safe(cap)}" if cap else f"File:{name}")
    if not rows:
        return ""
    attrs = f' mode="{mode}" heights="{height}"' if mode == "packed" else ""
    if caption:
        attrs += f' caption="{_pipe_safe(caption).replace(chr(34), "&quot;")}"'
    return f"\n<gallery{attrs}>\n" + "\n".join(rows) + "\n</gallery>\n"


def _multiple_image(params):
    p = _P(params)
    n = p.nonempty_named()
    items = []
    keys = sorted({int(m.group(1)) for k in n for m in [re.match(r"^image(\d+)$", k)] if m})
    if "image" in n and 1 not in keys:
        items.append((_filename(n["image"]), n.get("caption", "")))
    for i in keys:
        items.append((_filename(n[f"image{i}"]), n.get(f"caption{i}", "")))
    footer = n.get("footer", "")
    header = n.get("header", "") or n.get("caption", "") if len(items) != 1 else n.get("header", "")
    if footer:
        header = f"{header} {footer}".strip() if header else footer
    return _gallery_block(items, caption=header)


def _gallery_tpl(params):
    p = _P(params)
    n = p.nonempty_named()
    pos = [v for v in p.pos if v]
    items = []
    for i in range(0, len(pos), 2):
        cap = pos[i + 1] if i + 1 < len(pos) else ""
        items.append((_filename(pos[i]), cap))
    return _gallery_block(items, caption=n.get("title", "") or n.get("footer", ""))


def _plain_image_with_caption(params):
    p = _P(params)
    n = p.nonempty_named()
    img = n.get("image") or (p.pos[0] if p.pos else "")
    cap = n.get("caption") or (p.pos[1] if len(p.pos) > 1 else "")
    width = n.get("width") or n.get("imagesize") or "250px"
    if not img:
        return ""
    if re.match(r"^\d+$", width):
        width += "px"
    return f"[[File:{_filename(img)}|thumb|{width}|{_pipe_safe(cap)}]]" if cap else f"[[File:{_filename(img)}|{width}]]"


def _image_frame(params):
    p = _P(params)
    n = p.nonempty_named()
    content = n.get("content") or (p.pos[0] if p.pos else "")
    cap = n.get("caption", "")
    if not content:
        return ""
    return f"{content}\n''{cap}''" if cap else content


def _legend(params):
    p = _P(params)
    color = p.pos[0] if p.pos else ""
    text = p.pos[1] if len(p.pos) > 1 else ""
    if not color:
        return text
    return (f'<span style="display:inline-block;width:1.2em;height:1.2em;vertical-align:middle;'
            f'border:1px solid #aaa;background:{color}"></span> {text}').strip()


def _biochem_reaction_subunit(params):
    p = _P(params)
    n = p.nonempty_named()
    compound = n.get("compound", "")
    image = n.get("image", "")
    size = n.get("imagesize", "") or "150px"
    if re.match(r"^\d+$", size):
        size += "px"
    box = ('<div style="display:inline-block;text-align:center;vertical-align:top">'
           f'<div style="background:#c1e8c1;padding:0.1em 0.5em">{compound}</div>')
    if image:
        box += f"[[File:{_filename(image)}|{size}]]"
    return box + "</div>"


def _enzymatic_reaction(params):
    p = _P(params)
    n = p.nonempty_named()
    substrate = n.get("substrate", "")
    product = n.get("product", "")
    fwd = n.get("forward_enzyme", "")
    rev = n.get("reverse_enzyme", "")
    arrow = "⇌" if rev else "→"
    enzymes = " / ".join(x for x in (fwd, rev) if x)
    return (f'\n{{| class="wikitable" style="text-align:center"\n| {substrate}\n| {arrow} {enzymes}\n| {product}\n|}}\n')


# -- sister projects ---------------------------------------------------------

_SISTERS = {
    "commons": ("commons", "https://commons.wikimedia.org/wiki/{}"),
    "commons category": ("commons", "https://commons.wikimedia.org/wiki/Category:{}"),
    "commonscat": ("commons", "https://commons.wikimedia.org/wiki/Category:{}"),
    "commons category-inline": ("commons", "https://commons.wikimedia.org/wiki/Category:{}"),
    "commons-inline": ("commons", "https://commons.wikimedia.org/wiki/{}"),
    "wikiquote": ("wikiquote", "https://en.wikiquote.org/wiki/{}"),
    "wikisource": ("wikisource", "https://en.wikisource.org/wiki/{}"),
    "wikibooks": ("wikibooks", "https://en.wikibooks.org/wiki/{}"),
    "wikiversity": ("wikiversity", "https://en.wikiversity.org/wiki/{}"),
    "wikispecies": ("wikispecies", "https://species.wikimedia.org/wiki/{}"),
    "wiktionary": ("wiktionary", "https://en.wiktionary.org/wiki/{}"),
}


def _sister(name):
    label_key, pattern = _SISTERS[name]

    def fn(params):
        p = _P(params)
        target = (p.pos[0] if p.pos else "") or CONTEXT.get("page_title", "")
        if not target:
            return ""
        shown = p.pos[1] if len(p.pos) > 1 and p.pos[1] else target
        return f"{LABELS[label_key]}: [{_url(pattern.format(target.replace(' ', '_')))} {shown}]"
    return fn


# -- nuclides ---------------------------------------------------------------

_ELEMENTS = (
    "H Hydrogen,He Helium,Li Lithium,Be Beryllium,B Boron,C Carbon,N Nitrogen,O Oxygen,F Fluorine,"
    "Ne Neon,Na Sodium,Mg Magnesium,Al Aluminium,Si Silicon,P Phosphorus,S Sulfur,Cl Chlorine,"
    "Ar Argon,K Potassium,Ca Calcium,Sc Scandium,Ti Titanium,V Vanadium,Cr Chromium,Mn Manganese,"
    "Fe Iron,Co Cobalt,Ni Nickel,Cu Copper,Zn Zinc,Ga Gallium,Ge Germanium,As Arsenic,Se Selenium,"
    "Br Bromine,Kr Krypton,Rb Rubidium,Sr Strontium,Y Yttrium,Zr Zirconium,Nb Niobium,Mo Molybdenum,"
    "Tc Technetium,Ru Ruthenium,Rh Rhodium,Pd Palladium,Ag Silver,Cd Cadmium,In Indium,Sn Tin,"
    "Sb Antimony,Te Tellurium,I Iodine,Xe Xenon,Cs Caesium,Ba Barium,La Lanthanum,Ce Cerium,"
    "Pr Praseodymium,Nd Neodymium,Pm Promethium,Sm Samarium,Eu Europium,Gd Gadolinium,Tb Terbium,"
    "Dy Dysprosium,Ho Holmium,Er Erbium,Tm Thulium,Yb Ytterbium,Lu Lutetium,Hf Hafnium,Ta Tantalum,"
    "W Tungsten,Re Rhenium,Os Osmium,Ir Iridium,Pt Platinum,Au Gold,Hg Mercury,Tl Thallium,Pb Lead,"
    "Bi Bismuth,Po Polonium,At Astatine,Rn Radon,Fr Francium,Ra Radium,Ac Actinium,Th Thorium,"
    "Pa Protactinium,U Uranium,Np Neptunium,Pu Plutonium,Am Americium,Cm Curium,Bk Berkelium,"
    "Cf Californium,Es Einsteinium,Fm Fermium,Md Mendelevium,No Nobelium,Lr Lawrencium,"
    "Rf Rutherfordium,Db Dubnium,Sg Seaborgium,Bh Bohrium,Hs Hassium,Mt Meitnerium,Ds Darmstadtium,"
    "Rg Roentgenium,Cn Copernicium,Nh Nihonium,Fl Flerovium,Mc Moscovium,Lv Livermorium,"
    "Ts Tennessine,Og Oganesson"
)
_SYMBOL_OF = {}
_Z_OF = {}
for _z, _item in enumerate(_ELEMENTS.split(","), start=1):
    _sym, _name = _item.split(" ")
    _SYMBOL_OF[_name.lower()] = _sym
    _SYMBOL_OF[_sym.lower()] = _sym
    _Z_OF[_sym] = _z
_SYMBOL_OF.update({"aluminum": "Al", "cesium": "Cs", "sulphur": "S", "deuterium": "D", "tritium": "T"})
_Z_OF.update({"D": 1, "T": 1})


def _nuclide(stacked):
    def fn(params):
        p = _P(params)
        name = p.pos[0] if p.pos else ""
        mass = p.pos[1] if len(p.pos) > 1 else ""
        if not name:
            return ""
        sym = _SYMBOL_OF.get(name.strip().lower(), name.strip())
        z = _Z_OF.get(sym, "")
        if stacked and z and mass:
            return (f'<span style="white-space:nowrap"><span style="display:inline-block;vertical-align:-0.4em;'
                    f'line-height:1em;font-size:80%;text-align:right"><sup>{mass}</sup><br /><sub>{z}</sub>'
                    f"</span>{sym}</span>")
        return f"<sup>{mass}</sup>{sym}" if mass else sym
    return fn


_PARTICLES = {
    "electron": "e<sup>−</sup>", "positron": "e<sup>+</sup>", "proton": "p", "neutron": "n",
    "antiproton": "p̅", "neutrino": "ν", "antineutrino": "ν̅", "muon": "μ<sup>−</sup>",
    "alpha": "α", "beta": "β", "gamma": "γ", "photon": "γ", "pion": "π",
}


def _subatomic(params):
    p = _P(params)
    vals = [v for v in p.pos if v]
    if not vals:
        return ""
    name = vals[0].strip().lower()
    return _PARTICLES.get(name, vals[0])


# --------------------------------------------------------------------------
# Registry
# --------------------------------------------------------------------------

# Templates that carry no article content: maintenance tags, verification
# marks, navboxes without parameters are handled in sanitize.py. Dropping
# these is intentional and is reported as such.
META_DROP = {
    "pn", "dead link", "deadlink", "failed verification", "more citations needed",
    "more citations needed section", "more medical citations needed", "medical citation needed",
    "clarification needed", "full citation needed", "update inline", "update", "open access",
    "free access", "subscription required", "cbignore", "prone to spam", "huh?", "explain",
    "specify", "verify source", "additional citation needed", "contradictory inline",
    "non-primary source needed", "unreliable medical source", "new archival link needed",
    "reference page", "no references", "one source", "primary sources section", "technical",
    "overly detailed", "multiple issues", "missing information", "incomplete list",
    "empty section", "cleanup section", "request quotation", "how much", "fact",
    "cascite", "fdacite", "ebicite", "chemspidercite", "stdinchicite", "drugbankcite",
    "keggcite", "chemblcite", "pubchemcite", "comptoxcite", "ecacite", "echacite",
    "unicite", "unii", "lowercase title", "italic title", "hatnote group",
    "compact toc", "toc left", "toc right", "tocright", "spoken wikipedia", "pdb gallery",
    "external media", "library resources box", "wikidata", "cite wikidata",
    "authority control", "taxonbar", "bots", "nobots", "nobold", "pp", "good article",
    "featured article", "about", "for", "redirect", "redirect2", "redirect-distinguish",
    "other uses", "otheruses", "otheruses4", "other uses of", "for-multi",
    "stub", "nanomat", "physics-footer", "geology sidebar", "research sidebar", "subject bar",
    "portal", "portal bar", "sister project links", "wikipedia books", "nlm content",
    "creative commons text attribution notice", "interpro content", "eb1911 poster",
    "equationref", "equationnote", "numblk2", "owidslider", "vanchor", "ety",
    "diagonal split header", "location map~", "flatlist-end", "endflatlist", "end hlist",
    "hidden begin", "hidden end", "cot", "cob", "clear-both", "0", "glycolysisgluconeogenesis wp534",
    "cs1 config", "atc navboxes",
}


def build_handlers():
    d = {}

    # identifiers / links
    d["isbn"] = _isbn
    d["isbn?"] = _isbn
    d["issn"] = _simple_id("issn")
    d["pmid"] = _simple_id("pmid")
    d["pmc"] = _simple_id("pmc")
    d["doi"] = _simple_id("doi")
    d["arxiv"] = _simple_id("arxiv")
    d["bibcode"] = _simple_id("bibcode")
    d["jstor"] = _simple_id("jstor")
    d["oclc"] = _simple_id("oclc")
    d["lccn"] = _simple_id("lccn")
    d["s2cid"] = _simple_id("s2cid")
    d["asin"] = _simple_id("asin")
    d["hdl"] = _simple_id("hdl")
    d["ssrn"] = _simple_id("ssrn")
    d["gene"] = _gene
    d["meshname"] = _meshname
    d["mesh name"] = _meshname
    d["pdb"] = _pdb
    d["pdb link"] = _pdb
    d["pdbe-kb2"] = _pdbe_kb2
    d["ec number"] = _ec_number
    d["enzexplorer"] = _enzexplorer
    d["uniprot"] = _uniprot
    d["pfam"] = _pfam
    d["atc"] = _atc
    d["clinicaltrialsgov"] = _clinicaltrials
    d["icsc"] = _icsc
    d["pgch"] = _pgch
    d["us patent"] = _us_patent
    d["google books"] = _google_books
    d["h-phrases"] = _hp_phrases("H")
    d["p-phrases"] = _hp_phrases("P")
    for code in _GHS:
        d[code] = _ghs(code)
    d["orgsynth"] = _orgsynth
    d["ullmann"] = _ullmann
    d["goldbookref"] = _goldbookref
    for key in _BUNDLES:
        d[key] = _bundle(key)

    # short citations
    d["sfn"] = _sfn
    d["sfnp"] = _sfn
    d["harvnb"] = _harvnb
    d["harvp"] = _harv
    d["harv"] = _harv

    # inline formatting
    for n in ("sm", "sc", "smallcaps"):
        d[n] = _sm
    d["smallcaps all"] = _smallcaps_all
    d["anchor"] = _anchor
    d["prime"] = _prime
    d["pprime"] = _double_prime
    d["co2"] = _co2
    d["10^"] = _power_of_ten
    d["e"] = _e_notation
    d["su"] = _su
    d["frac"] = _frac
    d["overline"] = _overline
    for n in ("abbr", "tooltip", "abbrlink", "tip"):
        d[n] = _abbr
    d["mvar"] = _mvar
    d["math"] = _math
    d["mono"] = _mono
    d["gloss"] = _gloss
    d["circa"] = _circa
    d["as of"] = _as_of
    d["asof"] = _as_of
    d["not a typo"] = _passthrough_first
    d["respell"] = _respell
    d["transliteration"] = _italic_last
    d["tlit"] = _italic_last
    d["translit"] = _italic_last
    d["grc-transl"] = _italic_last
    d["wikt-lang"] = _wikt_lang
    d["langx"] = _langx
    d["langr"] = _langx
    d["lang unset italics"] = _passthrough_last
    d["in lang"] = _in_lang
    d["etymology"] = _etymology
    d["section link"] = _section_link
    d["slink"] = _section_link
    d["interlanguage link"] = _interlanguage
    d["annotated link"] = _annotated_link
    d["category see also"] = _category_see_also
    d["sort"] = _sort
    d["flag"] = _flag
    d["n/a"] = _na
    d["shy"] = lambda params: "&shy;"
    d["nbsp"] = lambda params: "&nbsp;"
    d["spaces"] = _spaces
    d["figure space"] = lambda params: "&#8199;"
    d["sdash"] = lambda params: "—"
    d["bull"] = lambda params: " • "
    d["pipe"] = lambda params: "&#124;"
    d["•"] = lambda params: " • "
    d["eqm"] = lambda params: "⇌"
    d["br"] = lambda params: "<br />"
    d["brk"] = lambda params: "<br />"
    d["usurped"] = _passthrough_first
    d["clear"] = _clear("both")
    d["clear left"] = _clear("left")
    d["clear right"] = _clear("right")
    d["-"] = _clear("both")
    d["pb"] = _pb

    # blocks
    for n in ("blockquote", "quote", "cquote", "quotation", "quote2", "rquote", "quote box"):
        d[n] = _quote_block
    d["poem quote"] = _poem_quote
    d["block indent"] = _block_indent
    d["bi"] = _block_indent
    d["refbegin"] = _refbegin
    d["refend"] = _refend
    d["div col"] = _div_col
    d["divcol"] = _div_col
    d["div col end"] = _div_col_end
    d["colend"] = _div_col_end
    d["columns-list"] = _columns_list
    d["hlist"] = _hlist
    d["flatlist"] = _plainlist
    d["plainlist"] = _plainlist
    d["bulleted list"] = _bulleted_list
    d["ordered list"] = _ordered_list
    d["unbulleted list"] = _unbulleted_list
    d["clade"] = _clade
    d["multiple image"] = _multiple_image
    d["gallery"] = _gallery_tpl
    d["plain image with caption"] = _plain_image_with_caption
    d["image frame"] = _image_frame
    d["legend"] = _legend
    d["biochem reaction subunit"] = _biochem_reaction_subunit
    d["enzymatic reaction"] = _enzymatic_reaction

    # sister projects
    for n in _SISTERS:
        d[n] = _sister(n)

    for n in ("clarify", "who", "when", "citation needed", "cn", "better source needed", "dubious",
              "according to whom", "by whom", "vague", "which", "why", "how"):
        d[n] = _tag_text
    d["url"] = _url_template
    d["gburl"] = lambda params: ""
    for n in ("nubase2020", "nubase2016", "nubase 2003", "nubase2003"):
        d[n] = lambda params: ""     # citation macros whose flags ("ref", "plain") are not content
    d["distinguish"] = _distinguish
    d["em"] = _em
    d["sic"] = _sic
    d["us$"] = _us_dollar
    d["ipa"] = _ipa
    d["youtube"] = _youtube
    d["omim"] = _omim
    d["proteopedia"] = _proteopedia
    d["hatnote"] = _hatnote
    d["excerpt"] = _excerpt
    d["multiref"] = _multiref
    d["multiref2"] = _multiref

    # nuclides
    d["nuclide"] = _nuclide(True)
    d["simplenuclide"] = _nuclide(False)
    d["subatomicparticle"] = _subatomic
    d["physics particle"] = _subatomic

    # no-output metadata (handled as "intentionally dropped")
    for n in META_DROP:
        d.setdefault(n, lambda params: "")
    return d
