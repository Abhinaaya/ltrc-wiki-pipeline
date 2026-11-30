"""03_translate.py with the Gemini call replaced by a scripted fake: checks that a
damaged answer is retried (not accepted), and that the best attempt is kept /
rejected according to ACCEPT_BEST_AFTER_RETRIES. No network, no API key."""

import importlib.util
import os
import pathlib
import re
import sys
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def load_translate_module():
    # stand-ins for packages that may not be installed; the real key is never used
    os.environ["GEMINI_API_KEY"] = "test-key-not-real"
    google = types.ModuleType("google")
    genai = types.ModuleType("google.genai")
    types_mod = types.ModuleType("google.genai.types")
    genai.Client = lambda api_key=None: object()
    genai.types = types_mod
    google.genai = genai
    sys.modules.setdefault("google", google)
    sys.modules.setdefault("google.genai", genai)
    sys.modules.setdefault("google.genai.types", types_mod)
    if "pandas" not in sys.modules:
        try:
            import pandas  # noqa: F401
        except ImportError:
            sys.modules["pandas"] = types.ModuleType("pandas")
    spec = importlib.util.spec_from_file_location("translate03", ROOT / "03_translate.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


SOURCE = ("[[File:Gluten Sources.png|right|thumb|upright=1.30|Examples of gluten.]]\n\n"
          "'''Gluten''' is a protein.<ref name=a>{{cite web|title=G|url=https://e.org/g}}</ref>\n\n"
          "[[Category:Proteins]]")


def fake_model(prompt):
    """Translate prose only; keeps every @@K token in place."""
    body = prompt.split("ARTICLE TEXT:", 1)[1] if "ARTICLE TEXT:" in prompt else prompt
    body = body.replace("Examples of gluten.", "గ్లూటెన్ ఉదాహరణలు.").replace("is a protein.", "ఒక ప్రోటీన్.") \
               .replace("Proteins", "ప్రోటీన్లు")
    return body.strip()


def corrupt_model(prompt):
    """Moves the first image token into the paragraph (the real corruption)."""
    out = fake_model(prompt)
    toks = re.findall(r"@@K\d+@@", out)
    out = out.replace(toks[0], "", 1)
    return out.replace("ఒక ప్రోటీన్.", "ఒక ప్రోటీన్." + toks[0], 1)


class TranslateFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = load_translate_module()

    def setUp(self):
        self.calls = 0
        self.mod.STRUCTURE_WARNINGS.clear()

    def scripted(self, *models):
        seq = list(models)

        def gen(prompt):
            self.calls += 1
            m = seq.pop(0) if len(seq) > 1 else seq[0]
            return m(prompt)

        self.mod.generate_with_retry = gen

    def test_good_answer_is_accepted_on_the_first_try(self):
        self.scripted(fake_model)
        out = self.mod.translate_chunk(SOURCE, 1, 1)
        self.assertEqual(self.calls, 1)
        self.assertIn("[[File:Gluten Sources.png|right|thumb|upright=1.30|గ్లూటెన్ ఉదాహరణలు.]]", out)
        self.assertEqual(self.mod.validate(SOURCE, out), [])

    def test_damaged_answer_is_retried_and_the_good_one_wins(self):
        self.scripted(corrupt_model, fake_model)
        out = self.mod.translate_chunk(SOURCE, 1, 1)
        self.assertEqual(self.calls, 2)
        self.assertEqual(self.mod.validate(SOURCE, out), [])
        self.assertEqual(self.mod.STRUCTURE_WARNINGS, [])

    def test_persistently_damaged_answer_is_kept_with_a_warning_by_default(self):
        self.scripted(corrupt_model)
        self.mod.ACCEPT_BEST_AFTER_RETRIES = True
        out = self.mod.translate_chunk(SOURCE, 1, 1)
        self.assertEqual(self.calls, self.mod.PROTECT_RETRIES)
        self.assertIsNotNone(out)
        self.assertEqual(len(self.mod.STRUCTURE_WARNINGS), 1)

    def test_persistently_damaged_answer_fails_the_chunk_when_strict(self):
        self.scripted(corrupt_model)
        self.mod.ACCEPT_BEST_AFTER_RETRIES = False
        try:
            self.assertIsNone(self.mod.translate_chunk(SOURCE, 1, 1))
        finally:
            self.mod.ACCEPT_BEST_AFTER_RETRIES = True

    def test_a_dropped_token_is_reinserted_instead_of_failing_the_chunk(self):
        src = "A sentence.<ref>One</ref> Another sentence.<ref>Two</ref> Last sentence.<ref>Three</ref>"

        def drops_one(prompt):
            body = fake_model(prompt)
            toks = re.findall(r"@@K\d+@@", body)
            return body.replace(toks[1], "")

        self.scripted(drops_one)
        out = self.mod.translate_chunk(src, 1, 1)
        self.assertIsNotNone(out)
        self.assertEqual(self.calls, 1)                    # no retries needed
        self.assertEqual(out.count("<ref>"), 3)

    def test_chunk_that_always_fails_is_retried_in_smaller_pieces(self):
        paras = [f"Paragraph number {n} is a protein.<ref>R{n}</ref>" for n in range(40)]
        big = "\n\n".join(paras)
        self.mod.SPLIT_FALLBACK_CHARS = 600

        def bad_on_big(prompt):
            body = prompt.split("ARTICLE TEXT:", 1)[1]
            if len(body) > 1500:                           # the long text is always mangled
                return "@@K0@@ broken output"
            return body.strip()

        self.scripted(bad_on_big)
        self.mod.ACCEPT_BEST_AFTER_RETRIES = False
        try:
            self.assertIsNone(self.mod.translate_chunk(big, 1, 1))     # whole chunk fails
            _, out = self.mod.translate_in_pieces(big, 1, 1, None)     # the fallback succeeds
        finally:
            self.mod.ACCEPT_BEST_AFTER_RETRIES = True
        self.assertIsNotNone(out)
        self.assertEqual(out.count("<ref>"), 40)

    def test_first_chunk_returns_title_and_validated_article(self):
        def titled(prompt):
            return "TITLE:\nగ్లూటెన్\n\nARTICLE:\n" + fake_model(prompt)

        self.scripted(titled)
        title, article = self.mod.translate_first_chunk(SOURCE, 1, 1, "Gluten")
        self.assertEqual(title, "గ్లూటెన్")
        self.assertEqual(self.mod.validate(SOURCE, article), [])


if __name__ == "__main__":
    unittest.main()
