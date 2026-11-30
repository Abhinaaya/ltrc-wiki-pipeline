import pathlib
import re
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import translate_protect as tp  # noqa: E402

SOURCE = (
    "{{Short description|Group of proteins}}\n"
    "[[File:Gluten Sources.png|right|thumb|upright=1.30|Examples of gluten, e.g. [[wheat]].]]\n\n"
    "'''Gluten''' is a protein.<ref name=a>{{cite web|title=Gluten|url=https://e.org/g?x=1}}</ref> More text.\n\n"
    "== Uses ==\n"
    "[[File:Wheat field.jpg|thumb|Wheat.]]\n"
    "[[File:NoCaption.png|thumb|100px]]\n"
    "<gallery mode=\"packed\">\nFile:A one.jpg|First\nFile:B two.jpg|Second\n</gallery>\n\n"
    "== References ==\n{{reflist|30em|refs=\n<ref name=b>Second source.</ref>\n}}\n\n"
    "{{Hormones}}\n{{shy}}\n{{DEFAULTSORT:Gluten}}\n"
    "[[Category:Proteins]]\n[[Category:Food|Sort]]\n"
)


def good_model(protected):
    """A translator that only touches prose: replaces English words, keeps every @@K token."""
    table = {"Group of proteins": "ప్రోటీన్ల సమూహం", "Examples of gluten, e.g.": "గ్లూటెన్ ఉదాహరణలు, ఉదా.",
             "is a protein.": "ఒక ప్రోటీన్.", "More text.": "మరింత పాఠ్యం.", "Uses": "ఉపయోగాలు",
             "References": "మూలాలు", "Wheat.": "గోధుమ.", "Gluten": "గ్లూటెన్", "Proteins": "ప్రోటీన్లు",
             "Food": "ఆహారం"}
    out = protected
    for k, v in sorted(table.items(), key=lambda kv: -len(kv[0])):
        out = out.replace(k, v)
    return out


class Protect(unittest.TestCase):
    def test_roundtrip_is_lossless(self):
        p, store = tp.protect(SOURCE)
        text, missing = tp.restore(p, store)
        self.assertEqual(text, SOURCE)
        self.assertEqual(missing, [])

    def test_image_link_is_protected_around_the_caption_only(self):
        p, store = tp.protect("[[File:Gluten Sources.png|right|thumb|upright=1.30|Examples of gluten.]]")
        self.assertNotIn("File", p)
        self.assertNotIn("Gluten Sources", p)
        self.assertIn("Examples of gluten.", p)            # caption is sent for translation
        self.assertEqual(len(store), 2)
        self.assertEqual(store[0], "[[File:Gluten Sources.png|right|thumb|upright=1.30|")
        self.assertEqual(store[1], "]]")

    def test_caption_with_nested_link_is_one_caption(self):
        p, store = tp.protect("[[File:A.png|thumb|See [[wheat]] and [[rye|Rye]].]]")
        self.assertEqual(store[0], "[[File:A.png|thumb|")
        self.assertEqual(store[1], "]]")
        self.assertIn("See [[wheat]] and [[rye|Rye]].", p)

    def test_image_without_caption_is_fully_protected(self):
        p, store = tp.protect("x [[File:NoCaption.png|thumb|100px]] y")
        self.assertEqual(p.count("@@K"), 1)               # one token, nothing to translate
        self.assertNotIn("NoCaption", p)

    def test_category_prefix_gallery_templates_are_protected(self):
        p, store = tp.protect(SOURCE)
        for forbidden in ("Category", "File:", "Hormones", "{{shy}}", "DEFAULTSORT", "reflist", "A one.jpg"):
            self.assertNotIn(forbidden, p)
        self.assertIn("Proteins", p)        # category NAMES are still translated

    def test_nested_tokens_are_restored_recursively(self):
        p, store = tp.protect("{{reflist|30em|refs=<ref name=b>S.</ref>}}")
        self.assertEqual(p.count("@@K"), 1)              # the whole reflist is one token
        text, missing = tp.restore(p, store)
        self.assertEqual(text, "{{reflist|30em|refs=<ref name=b>S.</ref>}}")
        self.assertEqual(missing, [])

    def test_refs_can_be_left_unprotected(self):
        p, _ = tp.protect("a<ref>Body text</ref>", protect_refs=False)
        self.assertIn("Body text", p)


class ReinsertMissing(unittest.TestCase):
    def test_dropped_ref_token_goes_back_next_to_its_sentence(self):
        src = ("First sentence.<ref>One</ref> Second sentence here.<ref>Two</ref> Third sentence.<ref>Three</ref>")
        p, store = tp.protect(src)
        toks = re.findall(r"@@K\d+@@", p)
        model = p.replace(toks[1], "")                      # the model dropped the middle token
        model = model.replace("First sentence.", "మొదటి వాక్యం.").replace("Second sentence here.", "రెండవ వాక్యం.") \
                     .replace("Third sentence.", "మూడవ వాక్యం.")
        text, missing = tp.restore(model, store)
        self.assertEqual(missing, [1])
        fixed = tp.reinsert_missing(p, model, missing)
        text, missing = tp.restore(fixed, store)
        self.assertEqual(missing, [])
        self.assertEqual(text.count("<ref>"), 3)
        # it lands between the first and the third reference, not at either end
        self.assertLess(text.index("One"), text.index("Two"))
        self.assertLess(text.index("Two"), text.index("Three"))

    def test_several_dropped_tokens_including_first_and_last(self):
        src = "A.<ref>1</ref> B.<ref>2</ref> C.<ref>3</ref> D.<ref>4</ref>"
        p, store = tp.protect(src)
        toks = re.findall(r"@@K\d+@@", p)
        model = p.replace(toks[0], "").replace(toks[3], "")
        text, missing = tp.restore(model, store)
        fixed = tp.reinsert_missing(p, model, missing)
        text, missing = tp.restore(fixed, store)
        self.assertEqual(missing, [])
        self.assertEqual(sorted(re.findall(r"<ref>(\d)</ref>", text)), ["1", "2", "3", "4"])


class Validate(unittest.TestCase):
    def roundtrip(self, model):
        p, store = tp.protect(SOURCE)
        out, missing = tp.restore(model(p), store)
        return out, missing

    def test_good_translation_passes(self):
        out, missing = self.roundtrip(good_model)
        self.assertEqual(missing, [])
        self.assertEqual(tp.validate(SOURCE, out), [])
        self.assertIn("[[File:Gluten Sources.png|right|thumb|upright=1.30|గ్లూటెన్ ఉదాహరణలు, ఉదా. [[wheat]].]]", out)
        self.assertIn("[[Category:ప్రోటీన్లు]]", out)

    def test_model_that_moves_the_image_prefix_is_detected_by_the_tokens(self):
        # the corruption seen in the live batch: prefix token moved into a paragraph,
        # a new complete link invented for the caption
        def bad(protected):
            toks = re.findall(r"@@K\d+@@", protected)
            out = good_model(protected)
            out = out.replace(toks[0], "", 1)           # first image's prefix goes missing here ...
            out = out.replace("ఒక ప్రోటీన్.", "ఒక ప్రోటీన్." + toks[0], 1)   # ... and shows up in a paragraph
            return out

        out, missing = self.roundtrip(bad)
        problems = tp.validate(SOURCE, out)
        self.assertTrue(problems or missing, "a moved image prefix must not pass unnoticed")

    def test_caption_with_paragraphs_in_the_source_passes(self):
        src = "[[File:A.png|thumb|One.\n\nTwo.]]\n\nText."
        out = "[[File:A.png|thumb|ఒకటి.\n\nరెండు.]]\n\nపాఠ్యం."
        self.assertEqual(tp.validate(src, out), [])
        # ... but the same shape is a problem when the SOURCE caption has no paragraphs
        src2 = "[[File:A.png|thumb|One.]]\n\nText."
        self.assertTrue(any("malformed image link" in p for p in tp.validate(src2, out)))

    def test_model_that_invents_an_image_is_detected(self):
        out, _ = self.roundtrip(good_model)
        out = out.replace("== ఉపయోగాలు ==", "== ఉపయోగాలు ==\n[[File:Bread.jpg|thumb|invented]]")
        self.assertTrue(any("file links" in p for p in tp.validate(SOURCE, out)))

    def test_dropped_closing_braces_refs_and_urls_are_detected(self):
        out, _ = self.roundtrip(good_model)
        broken = out.replace("}}</ref>", "}</ref>", 1)
        self.assertTrue(any("}}" in p for p in tp.validate(SOURCE, broken)))
        no_ref = out.replace("</ref>", "", 1)
        self.assertTrue(any("</ref>" in p for p in tp.validate(SOURCE, no_ref)))
        url = out.replace("https://e.org/g?x=1", "https://e.org/g")
        self.assertTrue(any("URL" in p for p in tp.validate(SOURCE, url)))

    def test_translated_namespace_is_detected(self):
        out, _ = self.roundtrip(good_model)
        bad = out.replace("[[Category:", "[[వర్గం:", 1)
        probs = tp.validate(SOURCE, bad)
        self.assertTrue(any("namespace" in p or "category links" in p for p in probs), probs)

    def test_truncated_translation_is_detected(self):
        src = "Paragraph of text. " * 60
        self.assertTrue(any("much shorter" in p for p in tp.validate(src, "కొంత మాత్రమే.")))
        self.assertEqual(tp.validate(src, "పేరా వచనం. " * 60), [])

    def test_unresolved_token_is_detected(self):
        self.assertTrue(any("token" in p for p in tp.validate("a", "a @@K7@@")))

    def test_dropped_template_is_detected(self):
        out, _ = self.roundtrip(good_model)
        bad = out.replace("{{shy}}", "")
        self.assertTrue(any("{{" in p for p in tp.validate(SOURCE, bad)))


if __name__ == "__main__":
    unittest.main()
