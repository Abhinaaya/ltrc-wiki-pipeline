import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import import_images as ii  # noqa: E402
from fake_wiki import FakeWiki, FakeResponse  # noqa: E402
from wiki_api import SciWikiClient  # noqa: E402


def en_page(nonfree=False, license_name="CC-BY-SA-4.0"):
    return {"imagerepository": "local", "imageinfo": [{"url": "https://upload.wikimedia.org/x.png", "extmetadata": {
        "NonFree": {"value": "true" if nonfree else ""}, "LicenseShortName": {"value": license_name},
        "Artist": {"value": "<a href='#'>Jane Doe</a>"}, "Credit": {"value": "Own work"},
        "UsageTerms": {"value": "Creative Commons Attribution-Share Alike 4.0"}}}]}


class Classify(unittest.TestCase):
    def test_commons_file_is_ok(self):
        self.assertEqual(ii.classify("A.png", {"imagerepository": "wikimediacommons"}, {})[0], "ok")

    def test_free_local_file_can_be_imported(self):
        self.assertEqual(ii.classify("A.png", {}, en_page())[0], "free-local")

    def test_fair_use_is_never_importable(self):
        self.assertEqual(ii.classify("A.png", {}, en_page(nonfree=True, license_name="Fair use"))[0], "non-free")
        self.assertEqual(ii.classify("A.png", {}, en_page(license_name="Fair use"))[0], "non-free")

    def test_extension_sciwiki_cannot_store_is_listed_not_uploaded(self):
        self.assertEqual(ii.classify("A.svg", {}, en_page())[0], "unsupported")

    def test_unknown_file_is_not_found(self):
        self.assertEqual(ii.classify("A.png", {}, {"missing": True})[0], "not-found")


class Helpers(unittest.TestCase):
    def test_files_in_finds_links_and_gallery_lines(self):
        t = "[[File:A b.png|thumb|x]] [[Image:C_d.jpg]]\n<gallery>\nFile:E.svg|cap\n</gallery>"
        self.assertEqual(ii.files_in(t), ["A b.png", "C d.jpg", "E.svg"])

    def test_description_keeps_attribution(self):
        d = ii.description_text("A b.png", en_page())
        self.assertIn("https://en.wikipedia.org/wiki/File:A_b.png", d)
        self.assertIn("Jane Doe", d)
        self.assertNotIn("<a", d)
        self.assertIn("CC-BY-SA-4.0", d)


class UploadFile(unittest.TestCase):
    def test_upload_recovers_from_badtoken_and_sends_token_with_file(self):
        class UploadWiki(FakeWiki):
            def post(self, url, data=None, files=None, timeout=None):
                if data and data.get("action") == "upload":
                    self.calls.append(("POST", dict(data)))
                    if self.valid_token is None or data.get("token") != self.valid_token:
                        return FakeResponse({"error": {"code": "badtoken", "info": "Invalid CSRF token."}})
                    self.pages["File:" + data["filename"]] = {"text": data["text"], "user": "Abhinaya", "revid": 1,
                                                              "bytes": files["file"][1]}
                    return FakeResponse({"upload": {"result": "Success"}})
                return super().post(url, data=data, timeout=timeout)

        w = UploadWiki()
        c = SciWikiClient("https://wiki.example/api.php", "Abhinaya", password="secret-pw", session=w,
                          sleep=lambda s: None, log=lambda m: None)
        c.login()
        w.valid_token = None            # cached token went stale
        res = c.upload_file("A_b.png", b"\x89PNG", "Imported", "== Summary ==")
        self.assertTrue(res.ok)
        self.assertEqual(w.pages["File:A_b.png"]["bytes"], b"\x89PNG")


if __name__ == "__main__":
    unittest.main()
