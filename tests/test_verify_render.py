import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from verify_render import analyze  # noqa: E402

MARK = ('<sup id="cite&#95;ref-{n}" class="reference"><a href="#cite_note-{n}">'
        '<span class="cite-bracket">&#91;</span>{n}<span class="cite-bracket">&#93;</span></a></sup>')


def page(html, categories=()):
    return {"text": html, "categories": [{"category": c} for c in categories]}


class Analyze(unittest.TestCase):
    def test_clean_page_with_references_is_ok(self):
        h = ("<p>Text" + MARK.format(n=1) + " more.</p>"
             '<div class="mw-references-wrap"><ol class="references"><li id="cite&#95;note-1">x</li></ol></div>')
        res = analyze(page(h))
        self.assertTrue(res["ok"], res["problems"])
        self.assertEqual(res["stats"]["reference_markers"], 1)
        self.assertEqual(res["stats"]["reference_list_entries"], 1)

    def test_isolated_marker_paragraphs_are_flagged(self):
        # what the live pages 30808/30865 looked like
        h = "<p>Text.</p>" + "".join(f"<p>{MARK.format(n=n)}\n</p>" for n in (32, 1, 17))
        res = analyze(page(h))
        self.assertFalse(res["ok"])
        self.assertEqual(res["stats"]["marker_only_paragraphs"], 3)
        self.assertTrue(any("isolated" in p for p in res["problems"]))
        self.assertTrue(any("no reference list" in p for p in res["problems"]))

    def test_paragraph_that_starts_with_a_marker_but_has_text_is_not_flagged(self):
        # real false positive (30813): "[25] text ... [26]" is a normal paragraph
        h = "<p>" + MARK.format(n=25) + " HFCS కోసం, మరియు పండ్లు." + MARK.format(n=26) + " </p>" \
            '<ol class="references"><li id="cite&#95;note-25">x</li></ol>'
        res = analyze(page(h))
        self.assertEqual(res["stats"]["marker_only_paragraphs"], 0)
        self.assertTrue(res["ok"], res["problems"])

    def test_cite_errors_are_flagged(self):
        h = '<p>A<strong class="error mw-ext-cite-error" lang="en">Cite error: Invalid &lt;ref&gt; tag</strong></p>'
        res = analyze(page(h))
        self.assertEqual(res["stats"]["cite_errors"], 1)
        self.assertTrue(any(p.startswith("Cite error") for p in res["problems"]))

    def test_red_template_and_image_links_are_flagged(self):
        h = ('<p><a href="/x" class="new" title="Template:Hormones (page does not exist)">Template:Hormones</a>'
             '<a href="/y" class="new" title="File:Gabaergic Neurons.png (page does not exist)">File:Gabaergic</a></p>')
        res = analyze(page(h))
        joined = " ".join(res["problems"])
        self.assertIn("Template:Hormones", joined)
        self.assertIn("File:Gabaergic Neurons.png", joined)

    def test_images_expected_but_none_rendered(self):
        res = analyze(page("<p>text</p>"), wikitext="[[File:A.png|thumb|x]] text")
        self.assertTrue(any("no image rendered" in p for p in res["problems"]))
        res = analyze(page('<p><img src="a.png"></p>'), wikitext="[[File:A.png|thumb|x]]")
        self.assertTrue(res["ok"])

    def test_script_errors_and_leaked_markup(self):
        res = analyze(page('<p><strong class="error"><span class="scribunto-error">Script error: No such module "X".</span></strong></p>'))
        self.assertTrue(any("Script error" in p or "Lua" in p for p in res["problems"]))
        res = analyze(page("<p>see {{cite web|x}} and [[Link]] here</p>"))
        self.assertTrue(any("leaked" in p for p in res["problems"]))

    def test_chemical_names_with_brackets_are_not_leaks(self):
        res = analyze(page("<p>(2S)-2-[[4-[(2-Amino-4-oxo)methylamino]benzoyl]amino]pentanedioic acid</p>"))
        self.assertTrue(res["ok"], res["problems"])

    def test_missing_categories_are_flagged(self):
        res = analyze(page("<p>x</p>"), wikitext="x\n[[Category:A]]")
        self.assertTrue(any("category" in p for p in res["problems"]))
        res = analyze(page("<p>x</p>", categories=["A"]), wikitext="x\n[[Category:A]]")
        self.assertTrue(res["ok"])

    def test_translated_category_namespace_shown_as_text_is_flagged(self):
        res = analyze(page("<p><a href='/x'>వర్గం:న్యూక్లియోటైడ్లు</a></p>"))
        self.assertTrue(any("వర్గం" in p for p in res["problems"]))


if __name__ == "__main__":
    unittest.main()
