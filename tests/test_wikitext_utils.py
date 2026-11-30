import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import wikitext_utils as wu  # noqa: E402


class PairBraces(unittest.TestCase):
    def test_simple_and_nested(self):
        t = "a {{x|{{y}}|z}} b"
        pairs = wu.pair_braces(t)
        self.assertEqual(t[2:pairs[2]], "{{x|{{y}}|z}}")
        self.assertIn(t.index("{{y"), pairs)

    def test_unclosed_template_is_literal_not_swallowing_the_rest(self):
        # the exact bug that deleted 85 % of "Glossary of chemical formulae"
        t = "| {{chem2|(CH3)2CHOH || [[x]]\n|-\n| {{chem2|AgBr}} || [[y]]\n"
        pairs = wu.pair_braces(t)
        starts = [m for m in range(len(t)) if t.startswith("{{", m)]
        self.assertEqual(len(starts), 2)
        self.assertNotIn(starts[0], pairs)          # unclosed one is literal
        self.assertIn(starts[1], pairs)             # the well-formed one is matched
        self.assertEqual(wu.unmatched_openers(t), [starts[0]])

    def test_math_and_nowiki_contents_are_opaque(self):
        t = "{{val|<math>x^{a}_{b}</math>}} and <nowiki>}}</nowiki> {{ok}}"
        pairs = wu.pair_braces(t)
        self.assertEqual(t[0:pairs[0]], "{{val|<math>x^{a}_{b}</math>}}")
        self.assertEqual(len([s for s in pairs]), 2)

    def test_comment_is_opaque(self):
        t = "{{a|<!-- }} --> b}}"
        self.assertEqual(wu.pair_braces(t)[0], len(t))

    def test_ref_body_is_its_own_scope(self):
        # unbalanced brace inside a <ref> must not pair with the {{ outside it
        t = "{{outer|<ref>{{broken</ref>}}"
        pairs = wu.pair_braces(t)
        self.assertEqual(pairs[0], len(t))
        self.assertEqual(len(pairs), 1)

    def test_triple_brace_parameter_is_literal(self):
        t = "{{{1|default}}} {{real}}"
        pairs = wu.pair_braces(t)
        self.assertEqual(list(pairs), [t.index("{{real")])


class SplitAndParams(unittest.TestCase):
    def test_split_ignores_nested_pipes(self):
        body = "cite web|title=[[A|B]]|url={{x|y}}|note=<ref>a|b</ref>"
        self.assertEqual(
            wu.split_params(body),
            ["cite web", "title=[[A|B]]", "url={{x|y}}", "note=<ref>a|b</ref>"],
        )

    def test_numbered_params_are_positional(self):
        p = wu.Params(["1=[https://e.org E]", "date=May 2020"])
        self.assertEqual(p.pos, ["[https://e.org E]"])
        self.assertEqual(p.named, {"date": "May 2020"})

    def test_explicit_number_overrides_and_gaps(self):
        p = wu.Params(["a", "3=c"])
        self.assertEqual(p.pos, ["a", "", "c"])

    def test_last_duplicate_wins_and_keys_lowercase(self):
        p = wu.Params(["Title = one", "title=two"])
        self.assertEqual(p.named["title"], "two")

    def test_equals_inside_value_is_kept(self):
        p = wu.Params(["url=https://x.org/?a=b"])
        self.assertEqual(p.named["url"], "https://x.org/?a=b")

    def test_find_link_end(self):
        t = "[[File:a.png|thumb|see [[B]] now]] tail"
        self.assertEqual(t[:wu.find_link_end(t, 0)], "[[File:a.png|thumb|see [[B]] now]]")
        self.assertEqual(wu.find_link_end("[[never closed", 0), -1)

    def test_strip_comments_keeps_nowiki(self):
        self.assertEqual(wu.strip_comments("a<!-- x -->b<nowiki><!-- y --></nowiki>"),
                         "ab<nowiki><!-- y --></nowiki>")


if __name__ == "__main__":
    unittest.main()
