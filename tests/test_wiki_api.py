import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from fake_wiki import FakeWiki  # noqa: E402
from wiki_api import LoginError, SciWikiClient, normalize_for_compare  # noqa: E402

API = "https://wiki.example/api.php"


def make(wiki=None, **kw):
    wiki = wiki or FakeWiki()
    logs, sleeps = [], []
    client = SciWikiClient(API, "Abhinaya", password=kw.pop("password", "secret-pw"), session=wiki,
                           sleep=sleeps.append, log=logs.append, **kw)
    return client, wiki, logs, sleeps


class Login(unittest.TestCase):
    def test_login_and_whoami(self):
        c, w, logs, _ = make()
        self.assertEqual(c.login(), "Abhinaya")
        self.assertTrue(w.logged_in)

    def test_wrong_password_raises_login_error_without_the_password(self):
        c, w, logs, _ = make(password="wrong-pw-123")
        with self.assertRaises(LoginError) as cm:
            c.login()
        self.assertNotIn("wrong-pw-123", str(cm.exception))
        self.assertNotIn("wrong-pw-123", repr(c))
        self.assertTrue(all("wrong-pw-123" not in str(l) for l in logs))

    def test_password_is_asked_lazily_and_only_once(self):
        asked = []
        w = FakeWiki()
        c = SciWikiClient(API, "Abhinaya", password_provider=lambda: asked.append(1) or "secret-pw",
                          session=w, sleep=lambda s: None, log=lambda m: None)
        self.assertEqual(asked, [])
        c.login()
        c.login()
        self.assertEqual(len(asked), 1)

    def test_every_request_has_a_timeout(self):
        c, w, _, _ = make()
        c.login()
        c.edit("Page", "text", "s")
        self.assertTrue(all(t is not None for t in w.timeouts))


class EditTokenHandling(unittest.TestCase):
    def test_success_sends_assert_user_and_token_last(self):
        c, w, _, _ = make()
        c.login()
        res = c.edit("Alpha", "Body", "sum")
        self.assertEqual(res.status, "saved")
        self.assertEqual(w.pages["Alpha"]["text"], "Body")
        edit_calls = [p for m, p in w.calls if p.get("action") == "edit"]
        self.assertEqual(edit_calls[0]["assert"], "user")
        self.assertEqual(list(edit_calls[0])[-1], "token")     # FakeWiki also asserts this

    def test_badtoken_is_recovered_by_refreshing_the_token(self):
        c, w, _, _ = make()
        c.login()
        w.edit_script = ["badtoken"]
        res = c.edit("Alpha", "Body", "sum")
        self.assertTrue(res.ok)
        self.assertEqual(res.retried, ["badtoken"])
        self.assertEqual(c.stats["logins"], 1)                  # no re-login needed

    def test_stale_token_cached_across_many_edits_is_refreshed_not_reused(self):
        c, w, _, _ = make()
        c.login()
        for i in range(5):
            self.assertTrue(c.edit(f"P{i}", "x", "s").ok)
        w.valid_token = None            # server forgot the token (e.g. session rotated)
        self.assertTrue(c.edit("P5", "x", "s").ok)

    def test_session_lost_mid_batch_triggers_relogin_and_the_edit_still_succeeds(self):
        # the live failure pattern: first N edits fine, then every edit "badtoken"
        c, w, _, _ = make()
        c.login()
        w.drop_session_after_edits = 3
        results = [c.edit(f"Page{i}", "text", "s") for i in range(8)]
        self.assertTrue(all(r.ok for r in results), [(r.code, r.info) for r in results])
        self.assertGreaterEqual(c.stats["logins"], 2)
        self.assertEqual(len(w.pages), 8)

    def test_assertuserfailed_triggers_relogin(self):
        c, w, _, _ = make()
        c.login()
        w.edit_script = ["assertuserfailed"]
        res = c.edit("Alpha", "Body", "sum")
        self.assertTrue(res.ok)
        self.assertEqual(res.retried, ["assertuserfailed"])
        self.assertEqual(c.stats["logins"], 2)

    def test_anonymous_csrf_token_is_detected_as_lost_login(self):
        c, w, _, _ = make()
        c.login()
        w.logged_in = False             # cookies lost: server now hands out "+\\"
        res = c.edit("Alpha", "Body", "sum")
        self.assertTrue(res.ok)
        self.assertEqual(res.retried, ["notloggedin"])

    def test_permanent_token_failure_gives_up_with_a_clear_code(self):
        c, w, _, _ = make(max_attempts=3)
        c.login()
        w.edit_script = ["badtoken"] * 10
        res = c.edit("Alpha", "Body", "sum")
        self.assertEqual((res.status, res.code), ("failed", "badtoken"))

    def test_unrecoverable_login_error_propagates(self):
        c, w, _, _ = make()
        c.login()
        w.logged_in = False
        w.login_fails = True
        with self.assertRaises(LoginError):
            c.edit("Alpha", "Body", "sum")


class TransientAndPermanentErrors(unittest.TestCase):
    def test_network_errors_timeouts_proxy_pages_and_503_are_retried(self):
        c, w, logs, sleeps = make()
        c.login()
        w.edit_script = ["network", "timeout", "html", "503"]
        res = c.edit("Alpha", "Body", "sum")
        self.assertTrue(res.ok)
        self.assertIn(7, sleeps)                                # Retry-After honoured
        self.assertGreaterEqual(c.stats["retries"], 4)

    def test_maxlag_waits_retry_after(self):
        c, w, _, sleeps = make()
        c.login()
        w.edit_script = ["maxlag"]
        self.assertTrue(c.edit("Alpha", "Body", "sum").ok)
        self.assertIn(3, sleeps)

    def test_non_retryable_api_errors_fail_immediately(self):
        for code in ("protectedpage", "abusefilter-disallowed", "contenttoobig", "spamblacklist",
                     "titleblacklist-forbidden", "blocked"):
            c, w, _, _ = make()
            c.login()
            w.edit_script = [{"error": {"code": code, "info": "nope"}}]
            res = c.edit("Alpha", "Body", "sum")
            self.assertEqual((res.status, res.code, res.attempts), ("failed", code, 1), code)
            self.assertNotIn("Alpha", w.pages)

    def test_captcha_is_reported(self):
        c, w, _, _ = make()
        c.login()
        w.edit_script = [{"edit": {"result": "Failure", "captcha": {"type": "simple", "id": "1"}}}]
        res = c.edit("Alpha", "Body", "sum")
        self.assertEqual((res.status, res.code), ("failed", "captcha"))

    def test_createonly_never_overwrites(self):
        c, w, _, _ = make()
        c.login()
        w.pages["Alpha"] = {"text": "someone else's", "user": "Other", "revid": 1}
        res = c.edit("Alpha", "mine", "sum", createonly=True)
        self.assertEqual((res.status, res.code), ("failed", "articleexists"))
        self.assertEqual(w.pages["Alpha"]["text"], "someone else's")

    def test_nochange_is_classified(self):
        c, w, _, _ = make()
        c.login()
        c.edit("Alpha", "Body", "s")
        self.assertEqual(c.edit("Alpha", "Body", "s").status, "nochange")


class ReviewFindings(unittest.TestCase):
    def test_upload_never_sends_ignorewarnings(self):
        class UploadWiki(FakeWiki):
            def post(self, url, data=None, files=None, timeout=None):
                if data and data.get("action") == "upload":
                    self.calls.append(("POST", dict(data)))
                    return __import__("fake_wiki").FakeResponse({"upload": {"result": "Success"}})
                return super().post(url, data=data, timeout=timeout)

        w = UploadWiki()
        c = SciWikiClient(API, "Abhinaya", password="secret-pw", session=w, sleep=lambda s: None, log=lambda m: None)
        c.login()
        c.upload_file("A.png", b"x", "c", "t")
        sent = [p for m, p in w.calls if p.get("action") == "upload"][0]
        self.assertNotIn("ignorewarnings", sent)      # "0" would still mean TRUE to MediaWiki

    def test_lost_reply_after_a_saved_createonly_edit_counts_as_success(self):
        c, w, _, _ = make()
        c.login()
        orig = w._edit
        state = {"n": 0}

        def flaky(p):
            state["n"] += 1
            r = orig(p)                       # the page IS saved ...
            if state["n"] == 1:
                raise __import__("requests").Timeout("reply lost")   # ... but the reply never arrives
            return r

        w._edit = flaky
        res = c.edit("Alpha", "Body", "s", createonly=True)
        self.assertTrue(res.ok, (res.code, res.info))
        self.assertEqual(w.pages["Alpha"]["text"], "Body")

    def test_retry_after_is_capped(self):
        c, w, _, sleeps = make()
        c.login()
        w.edit_script = [{"error": {"code": "ratelimited", "info": "x"}}]
        orig = w._edit

        def with_header(p):
            return orig(p)

        c._backoff(1, retry_after=86400)
        self.assertEqual(sleeps[-1], c.MAX_WAIT)

    def test_baserevid_is_sent_for_updates(self):
        c, w, _, _ = make()
        c.login()
        c.edit("Alpha", "Body", "s", baserevid=77)
        sent = [p for m, p in w.calls if p.get("action") == "edit"][0]
        self.assertEqual(sent["baserevid"], "77")
        self.assertEqual(list(sent)[-1], "token")


class Reading(unittest.TestCase):
    def test_get_pages_reports_missing_and_normalizes_titles(self):
        c, w, _, _ = make()
        w.pages["Alpha"] = {"text": "T", "user": "Abhinaya", "revid": 4}
        got = c.get_pages(["alpha", "Beta"])
        self.assertTrue(got["alpha"]["exists"])
        self.assertEqual(got["alpha"]["user"], "Abhinaya")
        self.assertFalse(got["Beta"]["exists"])

    def test_verify_saved_uses_mediawiki_normalisation(self):
        c, w, _, _ = make()
        c.login()
        text = "పొ Text   \n\n"            # trailing whitespace is stripped by MediaWiki
        c.edit("Alpha", text, "s")
        self.assertTrue(c.verify_saved("Alpha", text))
        self.assertFalse(c.verify_saved("Alpha", "something else"))

    def test_normalize_for_compare(self):
        self.assertEqual(normalize_for_compare("a\r\nb  \n"), "a\nb")


if __name__ == "__main__":
    unittest.main()
