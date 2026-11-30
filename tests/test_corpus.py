"""Invariants checked on the REAL downloaded/translated articles of the current
batch (data/articles.csv). Skipped automatically when the data is not present.
Offline: no network access."""

import csv
import pathlib
import re
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import config  # noqa: E402
import wikitext_utils as wu  # noqa: E402
from sanitize import sanitize_with_report  # noqa: E402

TEL = re.compile(r"[ఀ-౿]")
REF = re.compile(r"<ref\b[^>]*/>|<ref\b[^>]*>.*?</ref>", re.S | re.I)
FILE = re.compile(r"\[\[\s*(?:File|Image)\s*:\s*([^|\]\[\n]+)", re.I)


def load():
    if not config.ARTICLES_CSV.exists():
        return []
    out = []
    for r in csv.DictReader(open(config.ARTICLES_CSV, encoding="utf-8")):
        aid = r["article_id"]
        tr = config.TRANSLATED_DIR / f"{aid}.txt"
        raw = config.RAW_DIR / f"{aid}.txt"
        if tr.exists() and raw.exists():
            out.append((aid, r["english_title"], tr.read_text(encoding="utf-8"), raw.read_text(encoding="utf-8")))
    return out


ARTICLES = load()


def refonly_lines(text):
    outside = re.sub(r"<references\b[^>]*>.*?</references>", "", text, flags=re.S | re.I)
    return [l for l in outside.split("\n") if l.strip() and not REF.sub("", l).strip()]


@unittest.skipUnless(ARTICLES, "no translated articles in data/ (run the pipeline first)")
class RealArticles(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.results = {}
        for aid, title, tr, raw in ARTICLES:
            cls.results[aid] = (tr, raw) + sanitize_with_report(tr, raw_text=raw, page_title=title)

    def test_no_article_crashes_and_none_is_empty(self):
        for aid, (tr, raw, out, rep) in self.results.items():
            self.assertTrue(out.strip(), aid)

    def test_no_translated_prose_is_lost(self):
        """Telugu characters in the translation must survive (only page metadata such as
        {{Short description}} is dropped on purpose)."""
        for aid, (tr, raw, out, rep) in self.results.items():
            before, after = len(TEL.findall(tr)), len(TEL.findall(out))
            self.assertGreaterEqual(after, 0.9 * before, f"{aid}: {before} -> {after} Telugu characters")

    def test_no_isolated_reference_markers(self):
        for aid, (tr, raw, out, rep) in self.results.items():
            self.assertEqual(refonly_lines(out), [], f"{aid}: ref-only lines")

    def test_no_template_braces_left_except_native_magic(self):
        allowed = ("{{defaultsort", "{{displaytitle", "{{#")
        for aid, (tr, raw, out, rep) in self.results.items():
            for m in re.finditer(r"\{\{[^}\n]{0,40}", out):
                self.assertTrue(m.group(0).lower().startswith(allowed), f"{aid}: {m.group(0)!r}")

    def test_every_image_link_is_well_formed_and_comes_from_the_source(self):
        for aid, (tr, raw, out, rep) in self.results.items():
            # files named anywhere in the source (also template parameters such as
            # {{Biochem reaction subunit|image=X.svg}} or {{multiple image|image1=..}})
            raw_flat = re.sub(r"[_\s]+", " ", raw).lower()
            raw_names = {re.sub(r"[_\s]+", " ", n.strip()).lower() for n in FILE.findall(raw)}
            allow = wu.multi_paragraph_file_names(raw)
            for m in wu.file_opener_re().finditer(out):
                self.assertFalse(wu.file_link_is_malformed(out, m.start(), allow), f"{aid}: malformed image link")
            for n in FILE.findall(out):
                norm = re.sub(r"[_\s]+", " ", n.strip()).lower()
                if norm.startswith(("ghs-pictogram-", "flag of ")):   # drawn by {{GHS0x}} / {{flag}} handlers
                    continue
                self.assertTrue(norm in raw_names or norm in raw_flat,
                                f"{aid}: image {n!r} is not in the source article")

    def test_sanitizing_twice_changes_nothing(self):
        """Idempotency: a re-run on already sanitized text (e.g. after a manual
        edit of data/sanitized) must not delete or rewrite anything."""
        for aid, (tr, raw, out, rep) in self.results.items():
            again, _ = sanitize_with_report(out, raw_text=raw)
            self.assertEqual(again, out, f"{aid}: second pass changed the text")

    def test_categories_are_kept(self):
        for aid, (tr, raw, out, rep) in self.results.items():
            if re.search(r"\[\[\s*Category\s*:", raw, re.I):
                self.assertRegex(out, r"\[\[Category:", f"{aid}: lost all categories")
            self.assertNotIn("వర్గం:", out, aid)

    def test_every_reuse_has_a_definition(self):
        for aid, (tr, raw, out, rep) in self.results.items():
            def names(rx):
                # MediaWiki treats name=x, name="x" and name='x' as the same name
                return [n.strip("'\"") for n in re.findall(rx, out)]

            defined = set(names(r'<ref\b[^>]*\bname\s*=\s*([^\s/>]+|"[^"]*"|\'[^\']*\')[^>]*(?<!/)>'))
            for name in names(r'<ref\b[^>]*\bname\s*=\s*([^\s/>]+|"[^"]*"|\'[^\']*\')[^>]*/>'):
                self.assertIn(name, defined, f"{aid}: <ref name={name}> reused but never defined")

    def test_glossary_with_unclosed_chem2_is_complete(self):
        if "30831" not in self.results:
            self.skipTest("30831 not in this batch")
        tr, raw, out, rep = self.results["30831"]
        self.assertGreater(len(out), 0.9 * len(tr) * 0.6)
        self.assertGreater(out.count("|-"), 2500)
        self.assertIn("Zr<sub>3</sub>(PO<sub>4</sub>)<sub>4</sub>", out)

    def test_list_defined_references_article(self):
        if "30808" not in self.results:
            self.skipTest("30808 not in this batch")
        out = self.results["30808"][2]
        self.assertIn("<references>", out)
        # nothing but <references> belongs in the References section
        section = out[out.index("<div style=\"column-width:30em\">"):]
        self.assertEqual(re.sub(r"<references>.*?</references>", "", section, flags=re.S).count("<ref"), 0)


if __name__ == "__main__":
    unittest.main()
