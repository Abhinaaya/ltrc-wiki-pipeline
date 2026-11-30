"""
cite_format.py

Turns the parameters of a Wikipedia citation template ({{cite journal}},
{{cite web}}, {{cite book}}, {{citation}}, {{cite patent}}, ...) into one
readable line of plain wikitext that needs no template on SciWiki.

SciWiki has the Cite extension (<ref>) but none of the CS1 templates/modules,
so an unresolved {{cite journal|...}} renders as a red "Template:Cite journal"
link and every bibliographic detail is lost. This module keeps the details:

  authors (author / authorN / lastN+firstN / vauthors / authors / people),
  editors, translators, date / year / month, title (+ trans-title), chapter,
  container (journal / work / website / newspaper / magazine / encyclopedia),
  series, edition, place, publisher, volume, issue, pages / page / at,
  language, format/type, quote, url / chapter-url, archive-url + archive-date,
  access-date and the identifiers doi, PMID, PMC, ISBN, ISSN, arXiv, bibcode,
  JSTOR, OCLC, S2CID, ... (each rendered as a working link).

Nothing is invented: every value comes from the template; anything that is
not recognised is appended as "key: value" instead of being dropped.
"""

import re

# ---------------------------------------------------------------------------
# Identifiers
# ---------------------------------------------------------------------------

_ID_URL = {
    "doi": "https://doi.org/{}",
    "pmid": "https://pubmed.ncbi.nlm.nih.gov/{}",
    "pmc": "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC{}",
    "arxiv": "https://arxiv.org/abs/{}",
    "eprint": "https://arxiv.org/abs/{}",
    "bibcode": "https://ui.adsabs.harvard.edu/abs/{}",
    "jstor": "https://www.jstor.org/stable/{}",
    "issn": "https://search.worldcat.org/issn/{}",
    "eissn": "https://search.worldcat.org/issn/{}",
    "oclc": "https://search.worldcat.org/oclc/{}",
    "s2cid": "https://api.semanticscholar.org/CorpusID:{}",
    "hdl": "https://hdl.handle.net/{}",
    "ssrn": "https://ssrn.com/abstract={}",
    "lccn": "https://lccn.loc.gov/{}",
    "osti": "https://www.osti.gov/biblio/{}",
    "mr": "https://mathscinet.ams.org/mathscinet-getitem?mr={}",
    "zbl": "https://zbmath.org/?q=an:{}",
    "biorxiv": "https://doi.org/{}",
    "medrxiv": "https://doi.org/{}",
    "citeseerx": "https://citeseerx.ist.psu.edu/viewdoc/summary?doi={}",
    "rfc": "https://datatracker.ietf.org/doc/html/rfc{}",
    "asin": "https://www.amazon.com/dp/{}",
    "ol": "https://openlibrary.org/books/OL{}",
}

_ID_LABEL = {
    "pmid": "PMID", "pmc": "PMC", "arxiv": "arXiv", "eprint": "arXiv",
    "bibcode": "Bibcode", "jstor": "JSTOR", "issn": "ISSN", "eissn": "eISSN",
    "oclc": "OCLC", "s2cid": "S2CID", "hdl": "hdl", "ssrn": "SSRN",
    "lccn": "LCCN", "osti": "OSTI", "mr": "MR", "zbl": "Zbl",
    "biorxiv": "bioRxiv", "medrxiv": "medRxiv", "citeseerx": "CiteSeerX",
    "rfc": "RFC", "asin": "ASIN", "ol": "OL",
}

# Order in which identifiers are printed (CS1 order, ISBN handled separately)
_ID_ORDER = (
    "arxiv", "eprint", "biorxiv", "medrxiv", "bibcode", "doi", "hdl", "jstor",
    "lccn", "mr", "oclc", "ol", "osti", "pmc", "pmid", "rfc", "ssrn", "s2cid",
    "zbl", "citeseerx", "asin", "issn", "eissn",
)

_LANG_NAMES = {
    "de": "German", "fr": "French", "es": "Spanish", "it": "Italian",
    "ru": "Russian", "ja": "Japanese", "zh": "Chinese", "pt": "Portuguese",
    "nl": "Dutch", "sv": "Swedish", "pl": "Polish", "cs": "Czech",
    "da": "Danish", "no": "Norwegian", "fi": "Finnish", "hu": "Hungarian",
    "ko": "Korean", "ar": "Arabic", "he": "Hebrew", "tr": "Turkish",
    "uk": "Ukrainian", "la": "Latin", "el": "Greek", "hi": "Hindi",
    "te": "Telugu", "ta": "Tamil", "bn": "Bengali", "ro": "Romanian",
    "bg": "Bulgarian", "hr": "Croatian", "sr": "Serbian", "sk": "Slovak",
    "ca": "Catalan", "fa": "Persian", "id": "Indonesian", "th": "Thai",
    "vi": "Vietnamese", "grc": "Ancient Greek",
}

# Parameters that carry no bibliographic information (presentation / bot /
# maintenance flags). Everything NOT listed here and not consumed below is
# appended rather than silently dropped.
_IGNORED = {
    "url-status", "urlstatus", "df", "mode", "ref", "author-link", "editor-link",
    "subject-link", "title-link", "titlelink", "name-list-style", "name-list-format",
    "display-authors", "display-editors", "displayauthors", "last-author-amp",
    "lastauthoramp", "postscript", "separator", "bot", "fix-attempted",
    "doi-access", "pmc-embargo-date", "doi-broken-date", "s2cid-access",
    "arxiv-access", "bibcode-access", "jstor-access", "hdl-access", "pmid-access",
    "pmc-access", "ssrn-access", "osti-access", "url-access", "chapter-url-access",
    "title-access", "author-mask", "authormask", "no-pp", "nopp", "no-tracking",
    "template doc demo", "lay-url", "lay-source", "lay-date", "ignore-isbn-error",
    "class", "script-title", "script-chapter", "author-name-separator",
    "author-separator", "author-format", "editor-format", "access", "quote-page",
    "quote-pages", "interviewer-link", "translator-link", "id-access", "agency-link",
    "work-link", "website-link", "periodical-link", "journal-link", "magazine-link",
    "newspaper-link", "publisher-link", "contribution-link", "chapter-link",
    "orig-date", "orig-year", "origyear", "origdate", "department-link",
    "series-link", "volume-link", "language-link", "mode", "layurl",
}

_CONSUMED_BASE = {
    "title", "trans-title", "trans_title", "chapter", "trans-chapter", "contribution",
    "entry", "article", "url", "chapter-url", "chapterurl", "contribution-url", "entry-url",
    "journal", "work", "website", "newspaper", "magazine", "encyclopedia", "encyclopaedia",
    "periodical", "newspaper", "series", "publisher", "institution", "agency", "via",
    "place", "location", "publication-place", "edition", "volume", "issue", "number",
    "page", "pages", "p", "pp", "at", "date", "year", "month", "language", "lang",
    "format", "type", "medium", "quote", "archive-url", "archiveurl", "archive-date",
    "archivedate", "access-date", "accessdate", "publication-date", "orig-date",
    "isbn", "isbn13", "id", "department", "version", "degree", "docket", "others",
    "translator", "author", "authors", "vauthors", "people", "collaboration",
    "editor", "editors", "veditors", "last", "first", "author-first", "author-last",
    "display-authors", "inventor", "inventors", "assignee", "country", "number",
    "pubdate", "gdate", "fdate", "pridate", "status", "invent1", "title-link",
}


def _url(u):
    u = (u or "").strip()
    if not u:
        return ""
    if u.startswith("//"):
        u = "https:" + u
    return (
        u.replace(" ", "%20").replace("[", "%5B").replace("]", "%5D")
        .replace("|", "%7C").replace('"', "%22").replace("<", "%3C").replace(">", "%3E")
    )


_WIKILINK_RE = re.compile(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]")


def _label(s):
    """Text used as the label of an external link. A wikilink cannot be nested
    inside one ([[A|B]] -> B) and a stray [ or ] would end the link early."""
    s = _WIKILINK_RE.sub(lambda m: m.group(1), s or "")
    return s.replace("[", "&#91;").replace("]", "&#93;")


def _link(url, text):
    url = _url(url)
    if not url:
        return text
    return f"[{url} {_label(text)}]"


def _ident(kind, value):
    value = value.strip()
    if not value:
        return ""
    if kind == "pmc":
        value = re.sub(r"^PMC", "", value, flags=re.IGNORECASE)
    if kind == "doi":
        return f"doi:{_link(_ID_URL['doi'].format(value), value)}"
    label = _ID_LABEL.get(kind, kind.upper())
    tmpl = _ID_URL.get(kind)
    shown = ("PMC" + value) if kind == "pmc" else value
    if kind in ("arxiv", "eprint"):
        return f"{label}:{_link(tmpl.format(value), shown)}" if tmpl else f"{label}:{shown}"
    if kind == "hdl":
        return f"{label}:{_link(tmpl.format(value), shown)}"
    if tmpl:
        return f"{label} {_link(tmpl.format(value), shown)}"
    return f"{label} {value}"


def isbn_link(value):
    """'978-0-19-850289-0' -> '[[Special:BookSources/978-0-19-850289-0|ISBN 978-...]]'"""
    value = value.strip()
    if not value:
        return ""
    digits = re.sub(r"[^0-9Xx]", "", value)
    target = digits if digits else value
    return f"[[Special:BookSources/{target}|ISBN {value}]]"


# ---------------------------------------------------------------------------
# People
# ---------------------------------------------------------------------------

def _numbered(named, base_keys, max_n=60):
    """Collect e.g. author, author1, author2 ... (also `last`/`last1`)."""
    out = []
    misses = 0
    for n in range(1, max_n + 1):
        val = None
        for base in base_keys:
            for key in (f"{base}{n}", f"{base}-{n}"):
                if named.get(key):
                    val = named[key]
                    break
            if val:
                break
        if val is None and n == 1:
            for base in base_keys:
                if named.get(base):
                    val = named[base]
                    break
        if val:
            out.append(val)
            misses = 0
        else:
            misses += 1
            if misses >= 3:
                break
    return out


def _people(named, role):
    """Names for role in ('author', 'editor', 'translator', 'inventor').
    Returns a string or ''."""
    v = named.get("v" + role + "s") or named.get(role + "s")
    if role == "author" and not v:
        v = named.get("people")
    if v:
        names = v
        if named.get("display-authors", "").lower() == "etal" and role == "author":
            names += " et al."
        return names

    people = []
    misses = 0
    # Many spellings exist: last1/first1, lastN, author-last, author1-last ...
    for n in range(1, 61):
        suffixes = ("" if n == 1 else str(n), str(n))
        last = first = full = None
        for sfx in dict.fromkeys(suffixes):
            if role == "author":
                lasts = (f"last{sfx}", f"surname{sfx}", f"author-last{sfx}", f"author{sfx}-last",
                         f"author-surname{sfx}", f"author{sfx}-surname")
                firsts = (f"first{sfx}", f"given{sfx}", f"author-first{sfx}", f"author{sfx}-first",
                          f"author-given{sfx}", f"author{sfx}-given")
                fulls = (f"author{sfx}", f"author-name{sfx}", f"contributor{sfx}")
            elif role == "editor":
                lasts = (f"editor-last{sfx}", f"editor{sfx}-last", f"editor-surname{sfx}",
                         f"editor{sfx}-surname")
                firsts = (f"editor-first{sfx}", f"editor{sfx}-first", f"editor-given{sfx}",
                          f"editor{sfx}-given")
                fulls = (f"editor{sfx}",)
            elif role == "translator":
                lasts = (f"translator-last{sfx}", f"translator{sfx}-last")
                firsts = (f"translator-first{sfx}", f"translator{sfx}-first")
                fulls = (f"translator{sfx}",)
            else:  # inventor
                lasts = (f"inventor-last{sfx}", f"inventor{sfx}-last", f"inventor-surname{sfx}",
                         f"inventor{sfx}-surname")
                firsts = (f"inventor-first{sfx}", f"inventor{sfx}-first", f"inventor-given{sfx}",
                          f"inventor{sfx}-given")
                fulls = (f"inventor{sfx}",)
            last = last or next((named[k] for k in lasts if named.get(k)), None)
            first = first or next((named[k] for k in firsts if named.get(k)), None)
            full = full or next((named[k] for k in fulls if named.get(k)), None)
        if first and not last and full:
            last = full          # |author=Wilson |first=Thomas  ->  "Wilson, Thomas"
        if last or first:
            people.append(", ".join(x for x in (last, first) if x))
            misses = 0
        elif full:
            people.append(full)
            misses = 0
        else:
            misses += 1
            if misses >= 3:  # tolerate gaps (author1, author3) but stop eventually
                break
    if not people and role == "author" and named.get("collaboration"):
        return named["collaboration"]
    if people:
        s = "; ".join(people)
        if role == "author" and named.get("display-authors", "").lower() == "etal":
            s += "; et al."
        return s
    return ""


# ---------------------------------------------------------------------------
# Main formatter
# ---------------------------------------------------------------------------

_BOOKISH = {"cite book", "cite thesis", "cite report", "cite techreport", "cite document",
            "cite encyclopedia", "cite conference", "cite map"}


def _pages(named, journalish):
    pages = named.get("pages") or named.get("pp")
    page = named.get("page") or named.get("p")
    at = named.get("at")
    if at:
        return at
    if pages:
        return pages if journalish else f"pp. {pages}"
    if page:
        return page if journalish else f"p. {page}"
    return ""


def format_citation(named, kind="citation"):
    """named: dict of lower-case parameter name -> value (templates already
    resolved). kind: normalised template name, e.g. 'cite journal'.
    Returns one line of wikitext (never empty if any value was supplied)."""

    named = {k: v for k, v in named.items() if v is not None and v != ""}
    used = set()

    def g(*keys):
        for k in keys:
            if named.get(k):
                used.add(k)
                return named[k]
        return None

    # -- people ------------------------------------------------------------
    authors = _people(named, "author")
    editors = _people(named, "editor")
    translators = _people(named, "translator")
    if kind == "cite patent":
        inventors = _people(named, "inventor")
        authors = authors or inventors

    # -- date ----------------------------------------------------------------
    date = g("date", "publication-date")
    year = g("year")
    month = g("month")
    if not date and year:
        date = f"{month} {year}" if month else year
    elif date and year and year not in date:
        date = f"{date}, {year}"

    # -- titles ----------------------------------------------------------------
    chapter = g("chapter", "contribution")
    title = g("title", "article", "script-title") or (g("entry") if not chapter else None)
    trans_title = g("trans-title", "trans_title")
    trans_chapter = g("trans-chapter")
    url = g("url")
    chapter_url = g("chapter-url", "chapterurl", "contribution-url", "entry-url")
    container = g("journal", "work", "website", "newspaper", "magazine",
                  "encyclopedia", "encyclopaedia", "periodical")
    series = g("series")
    publisher = g("publisher", "institution")
    agency = g("agency")
    via = g("via")
    place = g("place", "location", "publication-place")
    edition = g("edition")
    volume = g("volume")
    issue = g("issue", "number") if kind != "cite patent" else None
    language = g("language", "lang")
    fmt = g("format", "type", "medium")
    quote = g("quote")
    isbn = g("isbn", "isbn13")
    department = g("department")
    version = g("version")
    degree = g("degree")
    docket = g("docket")
    others = g("others")

    journalish = bool(container and (volume or issue)) or kind in ("cite journal",)
    sentence = []

    # -- byline ----------------------------------------------------------------
    byline = authors or ""
    if date and authors:
        byline = f"{byline} ({date})"
        date_placed = True
    else:
        date_placed = False
    if byline:
        sentence.append(byline)

    # -- title block -----------------------------------------------------------
    def quoted(t, u):
        if not t:
            return ""
        shown = f"“{t}”" if not u else t
        return _link(u, f"“{t}”") if u else shown

    def italic(t, u):
        if not t:
            return ""
        return _link(u, f"''{t}''") if u else f"''{t}''"

    title_block = ""
    if chapter:
        chap = quoted(chapter, chapter_url or (url if not title else None))
        if trans_chapter:
            chap += f" [{trans_chapter}]"
        sentence.append(chap)
        if title:
            book = italic(title, url if not chapter_url or url else None)
            if trans_title:
                book += f" [{trans_title}]"
            if editors:
                eds = f"In {editors} ({'eds.' if ';' in editors or ' and ' in editors else 'ed.'})"
                sentence.append(eds)
                editors = ""
            sentence.append(book)
    elif title:
        use_italic = (not container) and (kind in _BOOKISH or kind == "citation") \
            and kind not in ("cite web", "cite news", "cite journal", "cite magazine")
        if kind in ("cite thesis", "cite conference", "cite press release"):
            use_italic = False
        block = italic(title, url) if use_italic else quoted(title, url)
        if trans_title:
            block += f" [{trans_title}]"
        sentence.append(block)
    elif url:
        sentence.append(_link(url, url))
    if chapter and chapter_url and url and not title:
        sentence.append(_link(url, url))

    if language and language.lower() not in ("en", "english"):
        lname = _LANG_NAMES.get(language.lower(), language)
        sentence[-1:] = [(sentence[-1] if sentence else "") + f" (in {lname})"]
    if fmt and sentence:
        sentence[-1] += f" ({fmt})"

    if editors:
        sentence.append(f"{editors} ({'eds.' if ';' in editors else 'ed.'})")
    if translators:
        sentence.append(f"{translators} (translator)")
    if others:
        sentence.append(others)

    # -- container / publication details ---------------------------------------
    pub = []
    if container:
        pub.append(f"''{container}''")
    if department:
        pub.append(department)
    if series:
        pub.append(series)
    if edition:
        pub.append(f"({edition} ed.)" if not re.search(r"ed\.?\)?$", edition, re.I) else f"({edition})")
    if version:
        pub.append(f"Version {version}")
    if degree:
        pub.append(degree)
    if docket:
        pub.append(f"Docket {docket}")
    imprint = f"{place}: {publisher}" if (place and publisher) else (publisher or place or "")
    if agency and agency != publisher:
        imprint = f"{imprint}; {agency}" if imprint else agency
    if via:
        imprint = f"{imprint} – via {via}" if imprint else f"via {via}"
    if imprint:
        pub.append(imprint)
    if volume and issue:
        vi = f"'''{volume}''' ({issue})"
    elif volume:
        vi = f"'''{volume}'''" if journalish else f"Vol. {volume}"
    elif issue:
        vi = f"({issue})"
    else:
        vi = ""
    pg = _pages(named, journalish)
    for k in ("pages", "pp", "page", "p", "at"):
        if named.get(k):
            used.add(k)
    if vi and pg:
        pub.append(f"{vi}: {pg}" if journalish else f"{vi}, {pg}")
    elif vi:
        pub.append(vi)
    elif pg:
        pub.append(pg)
    if date and not date_placed:
        pub.append(date)

    if kind == "cite patent":
        country = (g("country") or "").strip()
        number = (g("number") or "").strip()
        status = g("status")
        ref = f"{country} {number}".strip()
        if ref:
            sentence.append(_link(url, ref) if url and not title else ref)
        assignee = g("assignee")
        if assignee:
            sentence.append(assignee)
        for k in ("pubdate", "gdate", "fdate", "pridate"):
            v = g(k)
            if v:
                lab = {"pubdate": "Published", "gdate": "Issued", "fdate": "Filed", "pridate": "Priority"}[k]
                pub.append(f"{lab} {v}")
        if status:
            pub.append(status)

    sentence.extend(pub)

    if quote:
        sentence.append(f"“{quote}”")

    # -- identifiers -------------------------------------------------------------
    ids = []
    if isbn:
        ids.append(isbn_link(isbn))
    for key in _ID_ORDER:
        if named.get(key):
            used.add(key)
            ids.append(_ident(key, named[key]))
    extra_id = g("id")
    if extra_id:
        ids.append(extra_id)

    # -- archive / access ------------------------------------------------------
    archive_url = g("archive-url", "archiveurl")
    archive_date = g("archive-date", "archivedate")
    access_date = g("access-date", "accessdate")
    tail = []
    if archive_url or archive_date:
        if archive_url:
            arch = f"{_link(archive_url, 'Archived')} from the original"
        else:
            arch = "Archived from the original"
        if archive_date:
            arch += f" on {archive_date}"
        tail.append(arch)
    if access_date:
        tail.append(f"Retrieved {access_date}")

    # -- anything else that carried a value --------------------------------------
    leftovers = []
    for k, v in named.items():
        if k in used or k in _IGNORED or k in _CONSUMED_BASE:
            continue
        if re.match(r"^(author|editor|translator|inventor|last|first|surname|given|vauthors|authors)\d*(-.*)?$", k):
            continue
        if re.match(r"^(author|editor)\d*-(link|mask)$", k):
            continue
        if k.endswith(("-link", "-access", "-mask", "-format")):
            continue
        leftovers.append(f"{k}: {v}")

    segments = [s for s in sentence if s]
    text = ". ".join(_rstrip_dot(s) for s in segments)
    chunks = [text] if text else []
    chunks += ids
    chunks += tail
    chunks += leftovers
    if not chunks:
        return ""
    out = ". ".join(c for c in (_rstrip_dot(c) for c in chunks) if c)
    return out + "." if out else ""


def _rstrip_dot(s):
    s = (s or "").strip()
    if s.endswith(".") and not s.endswith(("..", ". .")) and not re.search(r"\b[A-Z]\.$", s):
        return s[:-1]
    return s
