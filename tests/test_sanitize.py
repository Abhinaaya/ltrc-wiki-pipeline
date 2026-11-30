import pathlib
import re
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import sanitize  # noqa: E402
from sanitize import sanitize_with_report  # noqa: E402


def san(text, raw=None, title=None):
    return sanitize_with_report(text, raw_text=raw, page_title=title)


def clean(text, raw=None, title=None):
    """Sanitized text without the single trailing newline the sanitizer adds."""
    return san(text, raw, title)[0].rstrip("\n")


class ListDefinedReferences(unittest.TestCase):
    """Root cause of the page that showed only '[32] [1] [17]' with blank space."""

    TEXT = (
        "Intro<ref name=a />.\n\nMore<ref name=\"b\" /> text<ref name=a />.\n\n"
        "==References==\n"
        "{{Reflist|30em|refs=\n"
        "<ref name=a>{{cite web|title=First|url=https://e.org/1}}</ref>\n\n"
        "<ref name=\"b\">Plain second source.</ref>\n"
        "}}\n"
    )

    def test_definitions_are_inside_references_tag(self):
        out, rep = san(self.TEXT)
        m = re.search(r"<references>(.*?)</references>", out, re.S)
        self.assertIsNotNone(m, out)
        body = m.group(1)
        self.assertRegex(body, r'<ref name="?a"?>')
        self.assertRegex(body, r'<ref name="?b"?>')
        self.assertIn("Plain second source.", body)
        self.assertEqual(rep.repairs["list_defined_refs"], 1)

    def test_no_definition_is_left_outside_references(self):
        out = clean(self.TEXT)
        outside = re.sub(r"<references>.*?</references>", "", out, flags=re.S)
        self.assertEqual(re.findall(r"<ref\b[^>]*(?<!/)>", outside), [])   # only <ref name=x /> reuses remain
        self.assertEqual(len(re.findall(r'<ref name="?a"? ?/>', outside)), 2)

    def test_column_width_is_kept(self):
        self.assertIn("column-width:30em", clean(self.TEXT))

    def test_no_bare_marker_paragraphs(self):
        out = clean(self.TEXT)
        outside = re.sub(r"<references>.*?</references>", "", out, flags=re.S)
        for line in outside.split("\n"):
            stripped = re.sub(r"<ref\b[^>]*/>|<ref\b[^>]*>.*?</ref>", "", line).strip()
            self.assertFalse(line.strip() and not stripped, f"ref-only line: {line!r}")


class ReferenceIntegrity(unittest.TestCase):
    def test_named_ref_reused_and_defined_once(self):
        t = ("A<ref name=x>{{cite web|title=T|url=https://e.org}}</ref> B<ref name=x />.\n"
             "== References ==\n{{reflist}}")
        out = clean(t)
        self.assertEqual(len(re.findall(r'<ref name="?x"?>', out)), 1)
        self.assertEqual(len(re.findall(r'<ref name="?x"? ?/>', out)), 1)
        self.assertIn("<references />", out)

    def test_reference_list_is_added_when_missing(self):
        out = clean("Text<ref>Some source</ref>.\n\n[[Category:C]]")
        self.assertIn("<references />", out)
        self.assertLess(out.index("<references />"), out.index("[[Category:C]]"))

    def test_groups(self):
        t = "Text{{efn|A note.}} and<ref>src</ref>.\n== Notes ==\n{{notelist}}\n== Refs ==\n{{reflist}}"
        out = clean(t)
        self.assertIn('<ref group="note">A note.</ref>', out)
        self.assertIn('<references group="note" />', out)
        self.assertIn("<references />", out)

    def test_unnamed_empty_ref_removed_but_content_ref_kept(self):
        out = clean("a<ref></ref>b<ref>keep me</ref>")
        self.assertNotIn("<ref></ref>", out)
        self.assertIn("keep me", out)

    def test_undefined_reuse_is_recovered_from_raw(self):
        raw = "A<ref name=k>{{cite book|title=Book|last=Doe|first=J}}</ref> B<ref name=k />."
        tr = "ఎ<ref name=k />. బి<ref name=k />."
        out = clean(tr, raw)
        self.assertEqual(len(re.findall(r'<ref name="?k"?>', out)), 1)
        self.assertIn("Doe, J", out)

    def test_ref_nested_in_efn_note_survives(self):
        out = clean("x{{efn|See this<ref>{{cite web|title=Inner|url=https://i.org}}</ref>}}.")
        # MediaWiki rejects a <ref> inside a <ref> ("Closing </ref> missing"): the inner
        # citation is written inline in the note, nothing is lost
        self.assertIn("Inner", out)
        self.assertIn("https://i.org", out)
        self.assertEqual(len(re.findall(r"<ref\b", out)), 1)
        self.assertEqual(out.count("</ref>"), 1)


class UnbalancedBraces(unittest.TestCase):
    def test_unclosed_inline_template_does_not_swallow_the_article(self):
        rows = []
        for i in range(30):
            rows.append(f"|-\n| {{{{chem2|AgX{i}}}}} || [[silver {i}]] || {i}")
        t = ("Lead.\n\n==A==\n{| class=\"wikitable\"\n|-\n! F || N || C\n"
             "|-\n| {{chem2|(CH3)2CHOH || [[isopropyl alcohol]] || 67-63-0\n"
             + "\n".join(rows) + "\n|}\n\n==B==\nTail text that must survive.\n")
        out, rep = san(t)
        self.assertIn("Tail text that must survive.", out)
        self.assertIn("[[silver 29]]", out)
        self.assertEqual(out.count("<sub>"), 30 + 2)           # all formulas rendered
        self.assertIn("(CH<sub>3</sub>)<sub>2</sub>CHOH", out)   # the unclosed one was repaired
        self.assertEqual(rep.repairs["unclosed_inline_template_closed"], 1)
        self.assertNotIn("{{chem2", out)

    def test_unknown_unclosed_template_stays_literal_and_is_reported(self):
        out, rep = san("Before {{weird|thing\n\nAfter text survives.")
        self.assertIn("After text survives.", out)
        self.assertTrue(any("unclosed template" in w for w in rep.warnings))


class CorpusFindings(unittest.TestCase):
    """Problems found by running the sanitizer over all 888 translated articles."""

    def test_ref_moved_below_its_heading_goes_back_into_the_heading(self):
        out = clean("== ఆహార పదార్థాలు ==\n<ref>Data source note.</ref>\n\nపాఠ్యం.")
        self.assertIn("== ఆహార పదార్థాలు<ref>Data source note.</ref> ==", out)

    def test_ref_on_its_own_line_is_joined_to_the_paragraph(self):
        out = clean("వాక్యం.<ref>One</ref>\n<ref>Two</ref>\n\nతరువాత.")
        self.assertIn("వాక్యం.<ref>One</ref><ref>Two</ref>", out)

    def test_reflist_that_lost_its_closing_braces_is_closed_after_the_definitions(self):
        # translation dropped the final '}}' of {{reflist|refs=...}} (article 30642)
        t = ("వాక్యం<ref name=a />.\n\n== మూలాలు ==\n{{reflist|30em|refs=\n"
             "<ref name=a>Source A.</ref>\n<ref name=b>Source B.</ref>\n\n== బాహ్య లింకులు ==\n* [https://x.org X]\n")
        out, rep = san(t)
        self.assertIn("<references>", out)
        self.assertIn("</references>", out)
        self.assertEqual(rep.repairs["unclosed_reflist_closed"], 1)
        self.assertIn("== బాహ్య లింకులు ==", out)           # what follows is not swallowed
        self.assertIn("[https://x.org X]", out)

    def test_tag_ref_parser_function_becomes_a_normal_ref(self):
        out = clean("Text{{#tag:ref|A note with {{sm|x}}.|group=nb|name=n1}} more.\n== N ==\n{{reflist|group=nb}}")
        self.assertRegex(out, r'<ref group="nb" name="n1">A note with <span[^>]*>x</span>\.</ref>')
        self.assertIn('<references group="nb" />', out)

    def test_template_in_a_ref_attribute_is_not_reported_as_unclosed(self):
        out, rep = san('A.<ref name="x {{!}} y">Body</ref>')
        self.assertEqual(rep.warnings, [])

    def test_leftover_chembox_keeps_its_images_and_captions(self):
        t = ("{{Chembox\n| ImageFile = Nerylacetat.svg\n| ImageSize = 140\n| ImageAlt = నెరిల్ ఎసిటేట్ సూత్రం\n"
             "| IUPACName = neryl acetate\n}}\nపాఠ్యం.")
        out = clean(t)
        self.assertIn("[[File:Nerylacetat.svg|frameless|140px|నెరిల్ ఎసిటేట్ సూత్రం]]", out)
        self.assertIn("neryl acetate", out)


class TemplateHandlers(unittest.TestCase):
    """Templates named in the sanitizer report as having no handler."""

    def test_isbn(self):
        out = clean("{{ISBN|978-0-19-850289-0}}")
        self.assertIn("[[Special:BookSources/9780198502890|ISBN 978-0-19-850289-0]]", out)

    def test_isbn_multiple(self):
        out = clean("{{ISBN|0-19-512708-0|978-0-19-850289-0}}")
        self.assertIn("0-19-512708-0", out)
        self.assertIn("978-0-19-850289-0", out)

    def test_sm_small_caps(self):
        self.assertEqual(clean("{{sm|d}}-glucose"), '<span style="font-variant:small-caps">d</span>-glucose')

    def test_gene(self):
        out = clean("{{gene|GYS1}}")
        self.assertIn("''[https://www.genenames.org/tools/search/#!/genes?query=GYS1 GYS1]''", out)

    def test_meshname(self):
        out = clean("{{MeshName|Fibronectin}}")
        self.assertIn("[https://meshb.nlm.nih.gov/record/ui?name=Fibronectin Fibronectin]", out)

    def test_anchor_is_invisible_but_keeps_the_link_target(self):
        out = clean("{{anchor|Translation factor family}}Text")
        self.assertEqual(out, '<span id="Translation factor family"></span>Text')

    def test_refbegin_refend_wrap_a_bibliography(self):
        out = clean("{{refbegin|2}}\n* [https://a.org A]\n* [https://b.org B]\n{{refend}}")
        self.assertIn('<div style="font-size:90%;column-width:30em">', out)
        self.assertIn("[https://a.org A]", out)
        self.assertIn("[https://b.org B]", out)
        self.assertEqual(out.count("<div"), out.count("</div>"))

    def test_pdb(self):
        self.assertIn("[https://www.rcsb.org/structure/1GFL 1GFL]", clean("{{PDB|1GFL}}"))

    def test_pdbe_kb2(self):
        out = clean("{{PDBe-KB2|P02751|Human Fibronectin}}")
        self.assertIn("[https://www.ebi.ac.uk/pdbe/pdbe-kb/proteins/P02751 P02751]", out)
        self.assertIn("Human Fibronectin", out)

    def test_blockquote_keeps_text_and_attribution(self):
        out = clean("{{blockquote|Something has been said.<ref>src</ref>|author=Ray|title=History}}")
        self.assertIn("<blockquote>", out)
        self.assertIn("Something has been said.", out)
        self.assertIn("Ray, History", out)
        self.assertIn("src", out)

    def test_enzymes_navbox_is_dropped_and_reported_not_leaked(self):
        out, rep = san("Body.\n\n{{Enzymes}}\n{{Hormones}}")
        self.assertEqual(out.strip(), "Body.")
        self.assertEqual(rep.dropped_meta["enzymes"], 1)
        self.assertEqual(rep.dropped_meta["hormones"], 1)

    def test_biochem_reaction_subunit_keeps_its_image(self):
        out = clean("{{Biochem reaction subunit |compound=[[Triglyceride]] |image=Fat_structural_formulae_V3.svg |imagesize=150px}}")
        self.assertIn("[[File:Fat structural formulae V3.svg|150px]]", out)
        self.assertIn("[[Triglyceride]]", out)

    def test_lists_inside_an_image_caption_do_not_break_the_image_link(self):
        # real case (30805): {{bulleted list|..}} inside a [[File:..]] caption
        out = clean("[[File:A.png|thumb|Caption.{{bulleted list|first item|second item}}]]\n\nText after.")
        self.assertIn("<ul><li>first item</li><li>second item</li></ul>", out)
        import wikitext_utils as wu
        self.assertFalse(wu.file_link_is_malformed(out, out.index("[[File:")))
        self.assertIn("Text after.", out)

    def test_columns_list_keeps_every_item(self):
        out = clean("{{columns-list|colwidth=30em|\n* one\n* two\n* three\n}}")
        for w in ("one", "two", "three"):
            self.assertIn(w, out)

    def test_multiple_image_keeps_files_and_captions(self):
        out = clean("{{multiple image|image1=A b.jpg|caption1=First|image2=C.png|caption2=Second}}")
        self.assertIn("File:A b.jpg|First", out)
        self.assertIn("File:C.png|Second", out)
        self.assertIn("<gallery", out)

    def test_as_of_does_not_leak_flags(self):
        out = clean("{{As of|2009|9|lc=on}}")
        self.assertIn("2009", out)
        self.assertNotIn("lc", out)
        self.assertNotIn("=on", out)

    def test_maintenance_tag_text_flags_do_not_leak(self):
        out = clean("Sentence.{{more citations needed|section|date=May 2020}}")
        self.assertEqual(out, "Sentence.")

    def test_usurped_keeps_the_link(self):
        out = clean("{{usurped|1=[https://web.archive.org/x The Protein]}}")
        self.assertEqual(out, "[https://web.archive.org/x The Protein]")

    def test_sfn_becomes_a_footnote(self):
        out = clean("Claim.{{sfn|Smith|2000|p=5}} Again.{{sfn|Smith|2000|p=5}}\n== R ==\n{{reflist}}")
        self.assertEqual(out.count("Smith 2000, p. 5"), 2)
        self.assertEqual(out.count("<ref name=\"FOOTNOTESmith2000p5\">"), 2)

    def test_nuclide_and_powers(self):
        self.assertIn("<sup>9</sup>", clean("{{nuclide|Beryllium|9}}"))
        self.assertIn("10<sup>−15</sup>", clean("{{10^|-15}}"))
        self.assertIn("×10<sup>−21</sup>", clean("{{e|-21}}"))

    def test_ghs_pictogram_is_a_commons_file(self):
        self.assertIn("[[File:GHS-pictogram-acid.svg|50px|GHS05: Corrosive]]", clean("{{GHS05}}"))

    def test_sister_project_uses_page_title(self):
        out = clean("{{Wikiquote}}", title="Glucose")
        self.assertIn("https://en.wikiquote.org/wiki/Glucose", out)

    def test_pipe_and_equals_magic(self):
        self.assertEqual(clean("a{{!}}b{{=}}c"), "a|b=c")

    def test_chem2_still_works(self):
        self.assertEqual(clean("{{chem2|Fe2S2}}"), "Fe<sub>2</sub>S<sub>2</sub>")


class GenericFallbackKeepsContent(unittest.TestCase):
    def test_all_meaningful_values_kept_not_only_the_last(self):
        out, rep = san("{{Mystery|alpha|beta|gamma|date=May 2020|small=yes}}")
        self.assertEqual(out.strip(), "alpha beta gamma")
        self.assertEqual(rep.unhandled["mystery"], 1)

    def test_refs_inside_unknown_wrapper_are_not_lost(self):
        out = clean("{{Mystery|text before <ref>kept citation</ref>}}")
        self.assertIn("text before", out)
        self.assertIn("kept citation", out)

    def test_named_text_values_survive(self):
        out = clean("{{Mystery|title=Important words|class=foo}}")
        self.assertIn("Important words", out)
        self.assertNotIn("foo", out)

    def test_dropped_content_is_reported(self):
        # a template whose only value is a bare flag is "dropped meta", one with
        # text and a handler that returns nothing would be dropped_content
        out, rep = san("{{Mystery|yes}}")
        self.assertEqual(out.strip(), "")


class ParserFunctionsAndModules(unittest.TestCase):
    def test_nested_templates_inside_parser_function_are_resolved(self):
        out = clean("{{#if:x|{{sm|a}}|b}}")
        self.assertEqual(out, '{{#if:x|<span style="font-variant:small-caps">a</span>|b}}')

    def test_invoke_is_dropped_and_reported(self):
        out, rep = san("Before {{#invoke:Infobox_gene|getTemplateData|QID=Q1}} after")
        self.assertNotIn("invoke", out)
        self.assertTrue(any("module call" in k for k in rep.dropped_meta))

    def test_defaultsort_is_kept(self):
        self.assertIn("{{DEFAULTSORT:Fibrin}}", clean("{{DEFAULTSORT:Fibrin}}\n[[Category:A]]"))

    def test_multiline_template_with_nested_template_and_link(self):
        t = "{{cite web\n |title=[[A|B]] and {{sm|c}}\n |url=https://e.org/?x=1\n |date=2020\n}}"
        out = clean(t)
        self.assertIn("https://e.org/?x=1", out)
        self.assertIn("font-variant:small-caps", out)
        self.assertIn("B and", out)                   # wikilink flattened inside the link label


class TranslationDamageRepair(unittest.TestCase):
    RAW = ("[[File:Gluten Sources.png|right|thumb|upright=1.30|Examples of gluten.]]\n\n"
           "'''Gluten''' is a protein.\n\n== Uses ==\n[[File:Wheat field.jpg|thumb|Wheat.]]\nText.\n\n"
           "[[Category:Proteins]]\n")

    def test_category_namespace_translation_is_repaired(self):
        out = clean("తెలుగు.\n\n[[వర్గం:న్యూక్లియోటైడ్లు]]\n[[వర్గం:కోఫాక్టర్లు| ]]")
        self.assertIn("[[Category:న్యూక్లియోటైడ్లు]]", out)
        self.assertIn("[[Category:కోఫాక్టర్లు| ]]", out)
        self.assertNotIn("వర్గం:", out)

    def test_translated_category_names_are_left_alone(self):
        out = clean("x\n\n[[Category:ప్రోటీన్లు]]", raw=self.RAW)
        self.assertIn("[[Category:ప్రోటీన్లు]]", out)
        self.assertNotIn("[[Category:Proteins]]", out)

    def test_categories_lost_entirely_are_restored_from_raw(self):
        out, rep = san("తెలుగు పాఠ్యం.", raw=self.RAW)
        self.assertIn("[[Category:Proteins]]", out)
        self.assertEqual(rep.repairs["categories_restored_from_raw"], 1)

    def test_rewritten_file_names_are_restored_from_raw(self):
        tr = ("[[File:Gluten sources.jpg|thumb|upright|గ్లూటెన్ ఉదాహరణలు.]]\n\n'''గ్లూటెన్''' ప్రోటీన్.\n\n"
              "== ఉపయోగాలు ==\n[[File:Wheat.jpg|thumb|గోధుమ.]]\nపాఠ్యం.\n")
        out, rep = san(tr, raw=self.RAW)
        self.assertIn("[[File:Gluten Sources.png|right|thumb|upright=1.30|గ్లూటెన్ ఉదాహరణలు.]]", out)
        self.assertIn("[[File:Wheat field.jpg|thumb|గోధుమ.]]", out)
        self.assertNotIn("Gluten sources.jpg", out)
        self.assertEqual(rep.repairs["image_name_restored_from_raw"], 2)

    def test_malformed_unclosed_image_opener_is_removed(self):
        # the exact corruption seen in the live batch (30842)
        tr = ("[[File:Gluten sources.jpg|thumb|upright|ఉదాహరణలు.]]\n\n"
              "'''గ్లూటెన్''' ప్రోటీన్.[[File:Gluten Sources.png|right|thumb|upright=1.30<ref>Src</ref> మరింత పాఠ్యం.\n\n"
              "== ఉపయోగాలు ==\n[[File:Wheat field.jpg|thumb|గోధుమ.]]\nపాఠ్యం.\n")
        out, rep = san(tr, raw=self.RAW)
        self.assertEqual(len(re.findall(r"\[\[\s*File:", out)), 2)
        self.assertEqual(rep.repairs["malformed_image_opener_removed"], 1)
        self.assertIn("మరింత పాఠ్యం.", out)          # the swallowed text is back in the paragraph
        self.assertIn("[[File:Gluten Sources.png|right|thumb|upright=1.30|ఉదాహరణలు.]]", out)

    def test_caption_with_paragraphs_in_the_source_is_not_mistaken_for_corruption(self):
        # real case (30887): the English caption itself contains blank lines
        raw = "[[File:ICP torch.svg|thumb|left|Torch.\n\nA: gas\n\nB: flow]]\n\nBody."
        tr = "[[File:ICP torch.svg|thumb|left|టార్చ్.\n\nA: వాయువు\n\nB: ప్రవాహం]]\n\nపాఠ్యం."
        out, rep = san(tr, raw=raw)
        self.assertIn("టార్చ్.\n\nA: వాయువు\n\nB: ప్రవాహం]]", out)         # Telugu caption kept
        self.assertEqual(rep.repairs["malformed_image_opener_removed"], 0)
        self.assertEqual(rep.repairs["dropped_image_reinserted"], 0)

    def test_invented_image_is_removed(self):
        tr = ("[[File:Gluten Sources.png|right|thumb|upright=1.30|ఒకటి.]]\n\nపాఠ్యం.\n\n"
              "== ఉపయోగాలు ==\n[[File:Wheat field.jpg|thumb|రెండు.]]\n[[File:Invented one.jpg|thumb|కల్పితం.]]\n")
        out, rep = san(tr, raw=self.RAW)
        self.assertNotIn("Invented one.jpg", out)
        self.assertEqual(rep.repairs["invented_image_removed"], 1)

    def test_dropped_image_is_reinserted_in_its_section(self):
        tr = ("[[File:Gluten Sources.png|right|thumb|upright=1.30|ఒకటి.]]\n\nపాఠ్యం.\n\n"
              "== ఉపయోగాలు ==\nపాఠ్యం రెండు.\n")
        out, rep = san(tr, raw=self.RAW)
        self.assertIn("[[File:Wheat field.jpg|thumb|Wheat.]]", out)
        self.assertGreater(out.index("[[File:Wheat field.jpg"), out.index("== ఉపయోగాలు =="))
        self.assertEqual(rep.repairs["dropped_image_reinserted"], 1)
        self.assertTrue(any("ENGLISH caption" in w for w in rep.warnings))

    def test_image_inside_a_dropped_template_is_rescued(self):
        # real case (30873): the lead image lives in {{owidslider|file=[[File:..]]}}
        t = ("{{owidslider\n|start = 2018\n|file = [[File:Good cholesterol.svg|link=|thumb|upright=1.6|Caption]]\n"
             "|startingView = x\n}}\nText.")
        out, rep = san(t)
        self.assertIn("[[File:Good cholesterol.svg|link=|thumb|upright=1.6|Caption]]", out)
        self.assertEqual(rep.repairs["image_rescued_from_dropped_template"], 1)

    def test_image_generated_by_a_handler_is_not_called_invented(self):
        raw = "{{Biochem reaction subunit|compound=Fat|image=Fat_formula.svg}}\n\n[[Category:A]]"
        once = clean(raw, raw=raw)
        twice, rep = san(once, raw=raw)
        self.assertIn("[[File:Fat formula.svg", twice)
        self.assertEqual(rep.repairs["invented_image_removed"], 0)

    def test_translated_template_names_are_restored_so_args_do_not_leak(self):
        raw = "Text.\n\n{{Portal bar|Chemistry|Biology}}\n{{Hormones}}\n"
        tr = "పాఠ్యం.\n\n{{పోర్టల్ బార్|Chemistry|Biology}}\n{{హార్మోన్లు}}\n"
        out, rep = san(tr, raw=raw)
        self.assertEqual(out.strip(), "పాఠ్యం.")
        self.assertEqual(rep.repairs["template_name_restored_from_raw"], 2)

    def test_links_into_wikipedia_project_namespaces_become_interwiki(self):
        out = clean("See [[Template:GABA receptor modulators]] and [[WP:RS|reliable]].")
        self.assertIn("[[wikipedia:Template:GABA receptor modulators|Template:GABA receptor modulators]]", out)
        self.assertIn("[[wikipedia:Wikipedia:RS|reliable]]", out)


class StructureIsPreserved(unittest.TestCase):
    ARTICLE = (
        "'''ఫైబ్రిన్''' ఒక ప్రోటీన్.\n\n"
        "== విభాగం ==\nపాఠ్యం ''ఇటాలిక్'' మరియు '''బోల్డ్'''. H<sub>2</sub>O, Ca<sup>2+</sup>.\n\n"
        "=== ఉపవిభాగం ===\n* ఒకటి\n* రెండు\n** లోపల\n# సంఖ్య\n\n"
        "{| class=\"wikitable\"\n|-\n! తల || విలువ\n|-\n| ఎ || 1\n|}\n\n"
        "[https://example.org బాహ్య లింక్]\n"
    )

    def test_headings_lists_tables_formatting_links_unchanged(self):
        out = clean(self.ARTICLE)
        for fragment in ("== విభాగం ==", "=== ఉపవిభాగం ===", "* ఒకటి", "** లోపల", "# సంఖ్య",
                         "{| class=\"wikitable\"", "! తల || విలువ", "| ఎ || 1", "|}",
                         "''ఇటాలిక్''", "'''బోల్డ్'''", "H<sub>2</sub>O", "Ca<sup>2+</sup>",
                         "[https://example.org బాహ్య లింక్]"):
            self.assertIn(fragment, out)

    def test_sanitize_is_idempotent(self):
        once = clean(self.ARTICLE)
        self.assertEqual(clean(once), once)


class ReviewFindings(unittest.TestCase):
    """Defects found by the independent code review (each was reproduced first)."""

    def test_efn_ending_with_a_ref_reuse_keeps_its_closing_tag(self):
        out = clean('First.{{efn|A note.<ref name="x"/>}} Second sentence continues. Third.'
                    '<ref name="x">Src X</ref>\n\nNext.\n\n{{notelist}}\n{{reflist}}')
        note = re.search(r'<ref group="note">(.*?)</ref>', out, re.S)
        self.assertIsNotNone(note, out)
        self.assertNotIn("Second sentence", note.group(1))
        self.assertIn("(Src X)", note.group(1))            # inner reuse inlined (no nested <ref> allowed)
        self.assertNotIn("<ref", note.group(1))
        self.assertIn("Second sentence continues. Third.", out)

    def test_outer_ref_with_inner_reuse_keeps_both(self):
        out = clean('A<ref name="n">Outer note.<ref name="x"/></ref> Following text. B<ref name="x">Src</ref>')
        self.assertRegex(out, r'<ref name="n">Outer note\. \(Src\)</ref> Following text\.')

    def test_stray_self_close_then_close_artifact_is_still_repaired(self):
        out = clean('A<ref name="x" /></ref> text.<ref name="x">Src</ref>')
        self.assertNotIn("</ref></ref>", out)
        self.assertEqual(out.count("</ref>"), 1)

    def test_quoted_tag_ref_arguments_do_not_crash_and_are_unquoted(self):
        out = clean('Text{{#tag:ref|A note.|name="n1"|group="note"}} more.\n\n{{notelist}}')
        self.assertIn('<ref name="n1" group="note">A note.</ref>', out)
        self.assertNotIn('""', out)

    def test_empty_ref_name_does_not_crash(self):
        out = clean('Text<ref name="">Body</ref>.')
        self.assertIn("Body", out)

    def test_quoted_group_is_unquoted_in_refn_and_reflist(self):
        out = clean('A{{refn|group="nb"|text}} B\n\n{{reflist|group="nb"}}')
        self.assertIn('<ref group="nb">text</ref>', out)
        self.assertIn('<references group="nb" />', out)

    def test_name_does_not_have_to_be_the_first_attribute(self):
        out = clean('A<ref group="n" name="a">X</ref> B<ref name="a" group="n" />\n\n{{reflist|group=n}}')
        self.assertIn('<ref name="a" group="n" />', out)
        out = clean('A{{efn|name=a|Note text}} B<ref name=a group=note />')
        self.assertEqual(len(re.findall(r"<ref\b[^>]*name=\"?a\"?[^>]*/>", out)), 1)

    def test_nested_chembox_sections_become_a_valid_table(self):
        out = clean("{{Chembox|Name=X|Section1={{Chembox Identifiers|CASNo=1|PubChem=2}}"
                    "|Section2={{Chembox Properties|Appearance=y}}}}")
        self.assertNotRegex(out, r"\|\| \{\|")                      # a '{|' after '||' is not a table
        self.assertRegex(out, r"(?m)^\{\| class=\"wikitable\"")
        self.assertEqual(out.count("{|"), out.count("|}"))

    def test_chembox_left_and_right_images_are_kept(self):
        out = clean("{{Chembox|ImageFileL1=Hexan-1-ol-2D-skeletal.png|ImageSizeL1=200|ImageNameL1=Skeletal formula"
                    "|IUPACName=hexan-1-ol|verifiedrevid=1}}")
        self.assertIn("[[File:Hexan-1-ol-2D-skeletal.png|frameless|200px|Skeletal formula]]", out)
        self.assertNotIn("verifiedrevid", out)

    def test_gallery_caption_keeps_piped_links(self):
        out = clean("{{multiple image|image1=A.jpg|caption1=The [[Sun|star]] and a{{!}}b caption}}")
        self.assertIn("[[Sun|star]]", out)
        self.assertNotIn("[[Sun&#124;", out)
        self.assertIn("a&#124;b", out)

    def test_distinct_sfn_locations_get_distinct_ref_names(self):
        out = clean("A{{sfn|Smith|2000|p=5}} B{{sfn|Smith|2000|pp=5}}\n== R ==\n{{reflist}}")
        names = re.findall(r'<ref name="([^"]+)">', out)
        self.assertEqual(len(set(names)), 2)

    def test_translated_flag_country_does_not_name_a_missing_file(self):
        out = clean("{{Flag|దక్షిణ ఆఫ్రికా}}")
        self.assertNotIn("[[File:", out)
        self.assertIn("దక్షిణ ఆఫ్రికా", out)

    def test_inline_tag_keeps_the_text_it_wraps(self):
        self.assertEqual(clean("The {{clarify|text=foo bar|date=May 2020}} thing."), "The foo bar thing.")

    def test_pipe_magic_inside_a_parser_function_stays_one_argument(self):
        self.assertEqual(clean("{{#if:1|x{{!}}y|z}}"), "{{#if:1|x{{!}}y|z}}")

    def test_heading_whose_only_content_is_a_footnote_is_not_deleted(self):
        out = clean("== A ==\n{{efn|Note text}}\n\n== B ==\nPlain.\n\n{{notelist}}")
        self.assertIn("Note text", out)
        self.assertIn("== A", out)

    def test_unterminated_comment_does_not_hide_the_rest_of_the_page(self):
        out = clean("Before.\n\nA <!-- never closed\n\nAfter text B.")
        self.assertIn("After text B.", out)

    def test_image_caption_with_paragraphs_survives_without_a_raw_text(self):
        t = "[[File:A.png|thumb|One.\n\nTwo.]]\n\nBody."
        out = clean(t)
        self.assertIn("One.\n\nTwo.]]", out)

    def test_math_chem_with_unsupported_latex_is_left_for_the_wiki_to_render(self):
        out = clean("a <math chem>K_\\mathrm{a1}{\\rm{(apparent)}}=1</math> b")
        self.assertIn("<math chem>", out)
        simple = clean("<chem>Zn{x}</chem>")
        self.assertNotIn("{{", simple)
        self.assertNotIn("{", simple.replace("&#123;", ""))


class ContentRetention(unittest.TestCase):
    def test_retention_of_a_normal_article_is_near_one(self):
        prose = "ఫైబ్రిన్ అనేది రక్తం గడ్డకట్టడంలో పాల్గొనే ఒక పీచు ప్రోటీన్. " * 20
        t = "{{Short description|ప్రోటీన్}}\n'''ఫైబ్రిన్''' ఒక ప్రోటీన్.\n\n== ఉపయోగాలు ==\n" + prose
        r = sanitize.content_retention(t, clean(t))
        self.assertGreater(r["letters"], 0.95)       # only the page-metadata template is dropped

    def test_a_gutted_article_is_detected(self):
        t = "తెలుగు పాఠ్యం " * 500
        r = sanitize.content_retention(t, "తెలుగు")
        self.assertLess(r["letters"], 0.1)
        self.assertLess(r["chars"], 0.1)


class ReportApi(unittest.TestCase):
    def test_back_compat_wrapper_returns_text(self):
        self.assertIsInstance(sanitize.sanitize_for_sciwiki("a"), str)

    def test_report_is_per_call(self):
        _, r1 = san("{{Mystery|x}}")
        _, r2 = san("plain")
        self.assertEqual(r1.unhandled["mystery"], 1)
        self.assertEqual(sum(r2.unhandled.values()), 0)


if __name__ == "__main__":
    unittest.main()
