"""A tiny in-memory MediaWiki Action API, enough to test login / csrf-token /
edit handling without a network. Behaviour can be scripted per test."""

import unicodedata

import requests


class FakeResponse:
    def __init__(self, payload=None, status=200, headers=None, text=None):
        self.status_code = status
        self.headers = headers or {}
        self._payload = payload
        self.text = text if text is not None else ("" if payload is None else str(payload))

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


class FakeWiki:
    """Acts as a requests.Session."""

    def __init__(self, password="secret-pw"):
        self.headers = {}
        self.password = password
        self.logged_in = False
        self.token_n = 0
        self.valid_token = None
        self.pages = {}                 # title -> {"text", "user", "revid"}
        self.calls = []                 # (method, params dict)
        self.revid = 100
        # scripted failures: list of callables / dicts consumed per edit call
        self.edit_script = []           # entries: "badtoken", "assertuserfailed", "maxlag", "network", "html", "503", dict(error=...)
        self.drop_session_after_edits = None   # lose login after N edits
        self.edits_done = 0
        self.login_fails = False
        self.timeouts = []

    # ---- requests.Session API ---------------------------------------------
    def get(self, url, params=None, timeout=None):
        self.timeouts.append(timeout)
        self.calls.append(("GET", dict(params or {})))
        return self._handle(dict(params or {}))

    def post(self, url, data=None, timeout=None):
        self.timeouts.append(timeout)
        self.calls.append(("POST", dict(data or {})))
        return self._handle(dict(data or {}))

    # ---- helpers -------------------------------------------------------------
    def new_token(self):
        self.token_n += 1
        self.valid_token = f"tok{self.token_n}+\\"
        return self.valid_token

    def _ok(self, payload):
        return FakeResponse(payload)

    def _handle(self, p):
        action = p.get("action")
        if action == "query" and p.get("meta") == "tokens":
            if p.get("type") == "login":
                return self._ok({"query": {"tokens": {"logintoken": "login+\\"}}})
            if not self.logged_in:
                return self._ok({"query": {"tokens": {"csrftoken": "+\\"}}})
            return self._ok({"query": {"tokens": {"csrftoken": self.new_token()}}})
        if action == "query" and p.get("meta") == "userinfo":
            if self.logged_in:
                return self._ok({"query": {"userinfo": {"id": 5, "name": "Abhinaya"}}})
            return self._ok({"query": {"userinfo": {"id": 0, "name": "1.2.3.4", "anon": True}}})
        if action == "clientlogin":
            if self.login_fails or p.get("password") != self.password or p.get("logintoken") != "login+\\":
                return self._ok({"clientlogin": {"status": "FAIL", "messagecode": "wrongpassword",
                                                 "message": "Incorrect username or password"}})
            self.logged_in = True
            self.valid_token = None
            return self._ok({"clientlogin": {"status": "PASS", "username": "Abhinaya"}})
        if action == "query" and p.get("prop") == "revisions":
            pages, normalized = [], []
            for t in p["titles"].split("|"):
                nt = t[:1].upper() + t[1:]
                if nt != t:
                    normalized.append({"from": t, "to": nt})
                pg = self.pages.get(nt)
                if pg is None:
                    pages.append({"title": nt, "missing": True})
                else:
                    pages.append({"title": nt, "revisions": [{
                        "revid": pg["revid"], "user": pg["user"], "timestamp": "2026-10-13T08:00:00Z",
                        "slots": {"main": {"content": pg["text"]}}}]})
            return self._ok({"query": {"normalized": normalized, "pages": pages}})
        if action == "edit":
            return self._edit(p)
        return self._ok({"error": {"code": "unknown_action", "info": action}})

    def _edit(self, p):
        # the token must be the LAST parameter (MediaWiki recommendation)
        keys = list(p.keys())
        assert keys[-1] == "token", f"token must be last, got {keys}"
        if self.edit_script:
            step = self.edit_script.pop(0)
            if step == "network":
                raise requests.ConnectionError("connection reset")
            if step == "timeout":
                raise requests.Timeout("timed out")
            if step == "html":
                return FakeResponse(None, text="<html>proxy error</html>")
            if step == "503":
                return FakeResponse({}, status=503, headers={"Retry-After": "7"})
            if step == "maxlag":
                return FakeResponse({"error": {"code": "maxlag", "info": "waiting for a database server"}},
                                    headers={"Retry-After": "3"})
            if step == "badtoken":
                self.valid_token = None
                return self._ok({"error": {"code": "badtoken", "info": "Invalid CSRF token."}})
            if step == "assertuserfailed":
                self.logged_in = False
                self.valid_token = None
                return self._ok({"error": {"code": "assertuserfailed", "info": "Assertion that the user is logged in failed."}})
            if isinstance(step, dict):
                return self._ok(step)
        if self.drop_session_after_edits is not None and self.edits_done >= self.drop_session_after_edits:
            self.logged_in = False          # the server forgets the session once (expiry / eviction)
            self.valid_token = None
            self.drop_session_after_edits = None
        if p.get("assert") == "user" and not self.logged_in:
            return self._ok({"error": {"code": "assertuserfailed", "info": "Assertion that the user is logged in failed."}})
        if p.get("token") != self.valid_token or self.valid_token is None:
            return self._ok({"error": {"code": "badtoken", "info": "Invalid CSRF token."}})
        title = p["title"][:1].upper() + p["title"][1:]
        text = unicodedata.normalize("NFC", p["text"]).rstrip()
        exists = title in self.pages
        if p.get("createonly") and exists:
            return self._ok({"error": {"code": "articleexists", "info": "The article you tried to create has been created already."}})
        if exists and self.pages[title]["text"] == text:
            self.edits_done += 1
            return self._ok({"edit": {"result": "Success", "nochange": True, "title": title}})
        self.revid += 1
        self.pages[title] = {"text": text, "user": "Abhinaya", "revid": self.revid}
        self.edits_done += 1
        return self._ok({"edit": {"result": "Success", "title": title, "newrevid": self.revid}})
