import contextlib
import csv
import importlib.util
import io
import json
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from fake_wiki import FakeWiki  # noqa: E402
from wiki_api import SciWikiClient  # noqa: E402


def load_uploader():
    spec = importlib.util.spec_from_file_location("upload04", ROOT / "04_upload.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ARTICLES = [
    ("30801", "Fibrin", "ఫైబ్రిన్"),
    ("30802", "Fibronectin", "ఫైబ్రోనెక్టిన్"),
    ("30803", "Folate", "ఫోలేట్"),
]


class UploadFlow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = pathlib.Path(self.tmp.name)
        self.data = d
        (d / "translated").mkdir()
        (d / "raw").mkdir()
        with open(d / "articles.csv", "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(["article_id", "english_title", "wikipedia_url", "translation_status", "upload_status"])
            for aid, en, _ in ARTICLES:
                w.writerow([aid, en, "https://en.wikipedia.org/wiki/" + en, "pending", "pending"])
        for aid, en, te in ARTICLES:
            (d / "translated" / f"{aid}_title.txt").write_text(te, encoding="utf-8")
            body = f"'''{te}''' ఒక పదార్థం.<ref>{{{{cite web|title={en}|url=https://e.org/{aid}}}}}</ref>\n\n== మూలాలు ==\n{{{{reflist}}}}\n"
            (d / "translated" / f"{aid}.txt").write_text(body, encoding="utf-8")
            (d / "raw" / f"{aid}.txt").write_text(f"'''{en}''' is a thing.\n", encoding="utf-8")
        self.up = load_uploader()
        up = self.up
        up.ARTICLES_CSV = d / "articles.csv"
        up.TRANSLATED_DIR = d / "translated"
        up.RAW_DIR = d / "raw"
        up.SANITIZED_DIR = d / "sanitized"
        up.STATE_FILE = d / "upload_state.json"
        up.LOG_FILE = d / "upload_log.jsonl"
        up.MAX_ARTICLES = 100
        up.USERNAME = "Abhinaya"
        self.wiki = FakeWiki()
        self.logs = []
        self.client = SciWikiClient("https://wiki.example/api.php", "Abhinaya", password="secret-pw",
                                    session=self.wiki, sleep=lambda s: None, log=self.logs.append)

    def run_main(self, *argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = self.up.main(["--no-render-check", "--delay", "0", *argv], client=self.client)
        return code, buf.getvalue()

    def state(self):
        return json.loads((self.data / "upload_state.json").read_text(encoding="utf-8"))

    def edits(self):
        return [p for m, p in self.wiki.calls if p.get("action") == "edit"]

    # ---------------------------------------------------------------------
    def test_dry_run_writes_nothing_and_needs_no_login(self):
        code, out = self.run_main()
        self.assertEqual(code, 0)
        self.assertIn("DRY RUN", out)
        self.assertEqual(self.edits(), [])
        self.assertFalse(self.wiki.logged_in)
        self.assertEqual(self.wiki.pages, {})
        self.assertEqual(out.count("would create"), 3)

    def test_live_creates_pages_with_attribution_and_records_state(self):
        code, out = self.run_main("--live")
        self.assertEqual(code, 0, out)
        self.assertEqual(set(self.wiki.pages), {t for _, _, t in ARTICLES})
        text = self.wiki.pages["ఫైబ్రిన్"]["text"]
        self.assertIn("ఫైబ్రిన్", text)
        self.assertIn("https://e.org/30801", text)                 # citation preserved
        self.assertIn("<references />", text)
        self.assertIn("ఇంగ్లీష్ వికీపీడియా", text)                   # attribution footer
        self.assertEqual({v["status"] for v in self.state().values()}, {"done"})
        self.assertTrue((self.data / "sanitized" / "30801.txt").exists())
        self.assertTrue(all(c["createonly"] == "1" for c in self.edits()))

    def test_rerun_skips_pages_that_are_already_identical(self):
        self.run_main("--live")
        n = len(self.edits())
        code, out = self.run_main("--live")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.edits()), n)                     # nothing written again
        self.assertEqual(out.count("UNCHANGED"), 3)

    def test_existing_page_that_differs_is_kept_unless_update_existing(self):
        self.wiki.pages["ఫైబ్రిన్"] = {"text": "OLD CONTENT", "user": "Abhinaya", "revid": 1}
        code, out = self.run_main("--live", "--ids", "30801")
        self.assertEqual(self.wiki.pages["ఫైబ్రిన్"]["text"], "OLD CONTENT")
        self.assertIn("KEPT EXISTING", out)
        self.assertEqual(self.edits(), [])
        code, out = self.run_main("--live", "--ids", "30801", "--update-existing")
        self.assertIn("ఫైబ్రిన్", self.wiki.pages["ఫైబ్రిన్"]["text"])
        self.assertNotEqual(self.wiki.pages["ఫైబ్రిన్"]["text"], "OLD CONTENT")
        self.assertIn("UPDATED", out)
        self.assertNotIn("createonly", self.edits()[0])            # updates are normal edits

    def test_page_last_edited_by_somebody_else_is_never_replaced_by_default(self):
        self.wiki.pages["ఫైబ్రిన్"] = {"text": "THEIR WORK", "user": "SomeoneElse", "revid": 1}
        code, out = self.run_main("--live", "--ids", "30801", "--update-existing")
        self.assertEqual(self.wiki.pages["ఫైబ్రిన్"]["text"], "THEIR WORK")
        self.assertIn("SomeoneElse", out)
        code, out = self.run_main("--live", "--ids", "30801", "--update-existing", "--overwrite-foreign")
        self.assertNotEqual(self.wiki.pages["ఫైబ్రిన్"]["text"], "THEIR WORK")

    def test_title_shared_with_another_article_id_protects_the_existing_page(self):
        (self.data / "translated" / "30500_title.txt").write_text("ఫైబ్రిన్", encoding="utf-8")   # older batch
        self.wiki.pages["ఫైబ్రిన్"] = {"text": "OLDER ARTICLE", "user": "Abhinaya", "revid": 1}
        code, out = self.run_main("--live", "--ids", "30801", "--update-existing")
        self.assertEqual(self.wiki.pages["ఫైబ్రిన్"]["text"], "OLDER ARTICLE")
        self.assertIn("30500", out)

    def test_failure_is_recorded_and_only_failed_articles_are_retried(self):
        self.wiki.edit_script = [{"error": {"code": "protectedpage", "info": "no"}}]
        code, out = self.run_main("--live", "--ids", "30801")
        self.assertEqual(code, 1)
        self.assertEqual(self.state()["30801"]["status"], "failed")
        self.assertEqual(self.state()["30801"]["code"], "protectedpage")
        self.assertIn("30801", out.split("failed IDs")[1])
        # next run: article 30802/30803 are done, only the failed one is attempted
        self.run_main("--live", "--ids", "30802,30803")
        before = len(self.edits())
        code, out = self.run_main("--live", "--retry-failed")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.edits()) - before, 1)
        self.assertEqual(self.state()["30801"]["status"], "done")

    def test_session_lost_in_the_middle_of_the_batch_does_not_fail_the_remaining_articles(self):
        self.wiki.drop_session_after_edits = 1
        code, out = self.run_main("--live")
        self.assertEqual(code, 0, out)
        self.assertEqual(len(self.wiki.pages), 3)
        self.assertGreaterEqual(self.client.stats["logins"], 2)
        self.assertEqual({v["status"] for v in self.state().values()}, {"done"})

    def test_missing_translation_and_bad_title_are_reported_not_fatal(self):
        (self.data / "translated" / "30802.txt").unlink()
        (self.data / "translated" / "30803_title.txt").write_text("Bad [title]", encoding="utf-8")
        code, out = self.run_main("--live")
        self.assertEqual(code, 0)
        self.assertIn("30802: translation file not found", out)
        self.assertIn("30803: title is not a valid wiki title", out)
        self.assertEqual(set(self.wiki.pages), {"ఫైబ్రిన్"})

    def test_content_loss_guard_refuses_to_publish_a_gutted_article(self):
        # simulate a sanitizer regression that deletes most of the text
        original = self.up.sanitize_with_report
        self.up.sanitize_with_report = lambda text, raw_text=None, page_title=None: (
            "ఒక", original("x", raw_text=None)[1])
        try:
            code, out = self.run_main("--live", "--ids", "30801")
            self.assertIn("content-loss guard", out)
            self.assertEqual(self.wiki.pages, {})
            code, out = self.run_main("--live", "--ids", "30801", "--allow-content-loss")
            self.assertEqual(len(self.wiki.pages), 1)
        finally:
            self.up.sanitize_with_report = original

    def test_password_and_tokens_never_appear_in_output_state_or_log(self):
        code, out = self.run_main("--live")
        blob = out + (self.data / "upload_state.json").read_text(encoding="utf-8") \
            + (self.data / "upload_log.jsonl").read_text(encoding="utf-8") + "\n".join(self.logs)
        self.assertNotIn("secret-pw", blob)
        self.assertNotIn("tok1", blob)

    def test_saved_text_is_read_back(self):
        code, out = self.run_main("--live", "--ids", "30801")
        self.assertIn("read back and identical", out)


class LegacyFlowCharacterization(unittest.TestCase):
    """Documents the failure of the OLD uploader against the same fake wiki:
    one token fetched once, never refreshed, no assert=user, no re-login."""

    def test_old_single_token_flow_fails_every_edit_after_the_session_is_lost(self):
        wiki = FakeWiki()
        wiki.logged_in = True
        token = wiki.get("x", {"action": "query", "meta": "tokens"}).json()["query"]["tokens"]["csrftoken"]
        wiki.drop_session_after_edits = 3
        ok = failed = 0
        for i in range(10):
            # (the old code also put "format" after "token"; ordered correctly here so the
            # fake only exercises the session-loss behaviour)
            r = wiki.post("x", {"action": "edit", "title": f"P{i}", "text": "t", "summary": "s",
                                "format": "json", "token": token}).json()
            if r.get("edit", {}).get("result") == "Success":
                ok += 1
            else:
                failed += 1
                self.assertEqual(r["error"]["code"], "badtoken")
        self.assertEqual((ok, failed), (3, 7))      # 3 saved, every later article "badtoken"


if __name__ == "__main__":
    unittest.main()
