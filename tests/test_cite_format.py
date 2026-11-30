import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from sanitize import sanitize_with_report  # noqa: E402


def cite(template):
    """Render one citation template through the real sanitizer."""
    out, _ = sanitize_with_report("<ref>" + template + "</ref>\n\n== R ==\n{{reflist}}")
    return out.split("<ref>", 1)[1].split("</ref>", 1)[0]


class Bibliography(unittest.TestCase):
    """F: author names, titles, publications, dates, pages, DOIs, ISBNs, URLs, access dates."""

    def test_journal_with_vancouver_authors_and_all_identifiers(self):
        s = cite("{{cite journal |vauthors=Pabst M, Bondili JS, Stadlmann J |title=Mass retention time "
                 "|journal=Anal. Chem. |volume=79 |issue=13 |pages=5051–7 |date=July 2007 |pmid=17539604 "
                 "|doi=10.1021/ac070363i |bibcode=2007AnaCh..79.5051P |pmc=1692935 |issn=0003-2700}}")
        for needle in ("Pabst M, Bondili JS, Stadlmann J", "July 2007", "Mass retention time", "Anal. Chem.",
                       "79", "(13)", "5051–7",
                       "https://pubmed.ncbi.nlm.nih.gov/17539604",
                       "https://doi.org/10.1021/ac070363i",
                       "https://ui.adsabs.harvard.edu/abs/2007AnaCh..79.5051P",
                       "PMC1692935", "0003-2700"):
            self.assertIn(needle, s)

    def test_web_citation_keeps_url_publisher_place_and_access_date(self):
        s = cite("{{cite web |last1=Arney |first1=Kat |title=Fibrin and fibrinogen |url=https://www.chemistryworld.com/x "
                 "|website=Chemistry World |publisher=Royal Society of Chemistry |access-date=25 November 2022 "
                 "|location=Cambridge, UK |date=31 May 2017}}")
        for needle in ("Arney, Kat", "31 May 2017", "[https://www.chemistryworld.com/x", "Fibrin and fibrinogen",
                       "Chemistry World", "Cambridge, UK: Royal Society of Chemistry", "Retrieved 25 November 2022"):
            self.assertIn(needle, s)

    def test_book_chapter_with_editors_edition_isbn_and_language(self):
        s = cite("{{Citation |last1=Weisel |first1=John W. |chapter=Fibrin Formation |date=2017 |title=Fibrous Proteins "
                 "|volume=82 |pages=405–456 |editor-last=Parry |editor-first=David A.D. |place=Cham |publisher=Springer "
                 "|doi=10.1007/978-3-319-49674-0_13 |isbn=978-3-319-49672-6 |last2=Litvinov |first2=Rustem I. "
                 "|edition=2nd |language=de}}")
        for needle in ("Weisel, John W.; Litvinov, Rustem I.", "2017", "Fibrin Formation", "Fibrous Proteins",
                       "Parry, David A.D.", "Cham: Springer", "pp. 405–456", "Special:BookSources/9783319496726",
                       "10.1007/978-3-319-49674-0_13", "2nd ed.", "in German"):
            self.assertIn(needle, s)

    def test_archive_details_are_kept(self):
        s = cite("{{cite web |title=T |url=https://a.org |archive-url=https://web.archive.org/web/2016/https://a.org "
                 "|archive-date=21 March 2016 |url-status=live |access-date=24 September 2015}}")
        self.assertIn("https://web.archive.org/web/2016/https://a.org", s)
        self.assertIn("21 March 2016", s)
        self.assertIn("Retrieved 24 September 2015", s)
        self.assertNotIn("url-status", s)

    def test_numbered_authors_and_unusual_spellings(self):
        s = cite("{{cite journal |last1=A |first1=B |last2=C |first2=D |author3=Plain Name |last4=Z |title=T |journal=J |year=2001}}")
        self.assertIn("A, B; C, D; Plain Name; Z", s)

    def test_author_with_separate_first_name_keeps_the_surname(self):
        s = cite("{{cite news |author=Wilson |first=Thomas |title=T |date=2017 |newspaper=N}}")
        self.assertIn("Wilson, Thomas", s)

    def test_entry_is_not_printed_twice(self):
        s = cite("{{cite encyclopedia |entry=Foo |encyclopedia=Bar |year=2000}}")
        self.assertEqual(s.count("Foo"), 1)

    def test_patent(self):
        s = cite("{{cite patent |country=US |number=4393236 |title=Production of salts |inventor=Klosa, Joseph "
                 "|gdate=12 July 1983 |url=https://patents.google.com/patent/US4393236}}")
        for needle in ("Klosa, Joseph", "Production of salts", "US 4393236", "12 July 1983",
                       "https://patents.google.com/patent/US4393236"):
            self.assertIn(needle, s)

    def test_biorxiv_and_arxiv(self):
        s = cite("{{cite bioRxiv |last1=Wang |first1=Ziyi |title=The eGFP sequence |date=2026-06-06 |biorxiv=10.64898/2026.06.01.1}}")
        self.assertIn("Wang, Ziyi", s)
        self.assertIn("https://doi.org/10.64898/2026.06.01.1", s)
        s = cite("{{cite arXiv |eprint=1234.5678 |last=A |first=B |title=T |year=2020}}")
        self.assertIn("https://arxiv.org/abs/1234.5678", s)

    def test_unknown_parameters_are_appended_not_dropped(self):
        s = cite("{{cite web |title=T |url=https://a.org |mystery-field=important value}}")
        self.assertIn("mystery-field: important value", s)

    def test_translated_parameter_names_do_not_lose_values(self):
        s = cite("{{cite web |శీర్షిక=ఒక శీర్షిక |url=https://a.org}}")
        self.assertIn("ఒక శీర్షిక", s)
        self.assertIn("https://a.org", s)

    def test_title_with_brackets_cannot_break_the_link(self):
        s = cite("{{cite journal |title=[Blood platelets: biochemistry] |url=https://a.org |journal=J}}")
        self.assertIn("https://a.org", s)
        self.assertNotIn("[Blood", s.replace("&#91;Blood", ""))   # the raw bracket must be escaped

    def test_title_with_wikilink_inside_external_link_label(self):
        s = cite("{{cite web |title=[[Hydrogen|H2]] production |url=https://a.org}}")
        self.assertIn("H2 production", s)
        self.assertNotIn("[[", s)

    def test_citation_inside_a_bulleted_list_outside_refs(self):
        out, _ = sanitize_with_report("* {{cite web |title=Further reading |url=https://f.org |publisher=Pub}}")
        self.assertIn("https://f.org", out)
        self.assertIn("Pub", out)

    def test_doi_isbn_pmid_standalone_templates(self):
        out, _ = sanitize_with_report("{{doi|10.1002/x}} {{pmid|123456}} {{issn|1559-0836}}")
        self.assertIn("https://doi.org/10.1002/x", out)
        self.assertIn("https://pubmed.ncbi.nlm.nih.gov/123456", out)
        self.assertIn("1559-0836", out)

    def test_bundle_citation_templates_keep_their_bibliography(self):
        out, rep = sanitize_with_report("<ref>{{Greenwood&Earnshaw2nd|page=228}}</ref>\n== R ==\n{{reflist}}")
        self.assertIn("Chemistry of the Elements", out)
        self.assertIn("p. 228", out)
        self.assertEqual(sum(rep.unhandled.values()), 0)


if __name__ == "__main__":
    unittest.main()
