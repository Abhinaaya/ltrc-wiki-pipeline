"""
wiki_api.py

A small MediaWiki Action-API client with robust login and CSRF-token handling,
used by 04_upload.py.

Why this exists (the "badtoken: Invalid CSRF token" failures)
-------------------------------------------------------------
The old uploader logged in once, fetched ONE csrf token, and reused it for all
100 edits without ever checking that the session was still logged in. It had
no timeout, no retry, no `assert=user` and treated every non-"Success"
response the same, so as soon as the session or token stopped being valid
(session expired / evicted on the server, cookies lost, a dropped connection
that left the client in a different state) EVERY remaining article failed with
"badtoken" and the script just carried on. The live wiki shows exactly that
pattern: pages 30801-30851 were saved 08:11-08:26, then 10 consecutive
articles failed, a few later ones went through, the rest failed.

What this client does instead
-----------------------------
* every edit sends `assert=user`, so a lost login is reported as
  `assertuserfailed` (a clear signal) instead of a misleading "badtoken";
* the csrf token is cached but never trusted blindly: on `badtoken` /
  `notoken` it is re-fetched and the edit retried; on a second failure, or on
  `assertuserfailed`, the client logs in again (the password is kept only in
  this object's memory, never written or logged) and retries;
* an anonymous token ("+\\") is detected and treated as "not logged in";
* the token is sent as the LAST POST parameter (MediaWiki's recommendation,
  so a truncated body can never carry a valid token with partial text);
* `maxlag`, `ratelimited` and `readonly` are waited out (honouring
  Retry-After); connection errors, timeouts, HTTP 429/5xx and non-JSON error
  pages (WAF/proxy) are retried with exponential backoff; every request has
  a timeout;
* the outcome of an edit is classified (saved / nochange / failed + the API
  error code) so callers can retry only what is retryable, and the saved text
  can be read back and compared (verify_saved) -- "Success" alone is not proof.
"""

import time
import unicodedata
from dataclasses import dataclass, field

import requests

DEFAULT_USER_AGENT = "WikipediaToSciWikiUploader/2.0 (IIIT Hyderabad student project)"

# API error codes after which re-fetching the token / logging in again helps
TOKEN_ERRORS = {"badtoken", "notoken"}
SESSION_ERRORS = {"assertuserfailed", "assertbotfailed", "notloggedin", "mustbeloggedin"}
# transient server conditions: wait and retry the same request
TRANSIENT_ERRORS = {"maxlag", "ratelimited", "readonly", "internal_api_error_DBConnectionError",
                    "internal_api_error_DBQueryError"}


class WikiError(Exception):
    def __init__(self, message, code=None, data=None):
        super().__init__(message)
        self.code = code
        self.data = data


class LoginError(WikiError):
    pass


class NotLoggedIn(WikiError):
    pass


@dataclass
class EditResult:
    status: str                     # "saved" | "nochange" | "failed"
    code: str = ""                  # API error code when failed
    info: str = ""
    revid: int = 0
    attempts: int = 1
    retried: list = field(default_factory=list)   # codes that were recovered from

    @property
    def ok(self):
        return self.status in ("saved", "nochange")


def normalize_for_compare(text):
    """MediaWiki saves text NFC-normalised, with trailing whitespace removed
    and \\r\\n -> \\n. Compare after applying the same normalisation."""
    return unicodedata.normalize("NFC", text.replace("\r\n", "\n")).rstrip()


class SciWikiClient:
    def __init__(
        self,
        api_url,
        username,
        password=None,
        password_provider=None,
        session=None,
        user_agent=DEFAULT_USER_AGENT,
        timeout=(15, 180),
        max_attempts=5,
        maxlag=5,
        sleep=time.sleep,
        log=print,
    ):
        self.api_url = api_url
        self.username = username
        self._password = password
        self._password_provider = password_provider
        self.session = session or requests.Session()
        self.session.headers["User-Agent"] = user_agent
        self.timeout = timeout
        self.max_attempts = max_attempts
        self.maxlag = maxlag
        self._sleep = sleep
        self._log = log
        self._csrf = None
        self.stats = {"logins": 0, "token_refreshes": 0, "retries": 0}

    def __repr__(self):  # never expose credentials / tokens
        return f"<SciWikiClient {self.api_url} user={self.username!r}>"

    # ------------------------------------------------------------------
    # transport
    # ------------------------------------------------------------------

    MAX_WAIT = 120   # seconds; a server-sent Retry-After is never obeyed beyond this

    def _backoff(self, attempt, retry_after=None):
        delay = min(retry_after, self.MAX_WAIT) if retry_after else min(2 ** attempt, 60)
        self.stats["retries"] += 1
        self._sleep(delay)

    def _request(self, params, post=True):
        """One logical API call with retries for network / server problems.
        Returns the decoded JSON (which may contain an "error" member)."""
        # format options go FIRST so that a "token" in `params` stays the last field
        full = {"format": "json", "formatversion": "2"}
        full.update(params)
        params = full
        last = None
        for attempt in range(1, self.max_attempts + 1):
            try:
                if post:
                    r = self.session.post(self.api_url, data=params, timeout=self.timeout)
                else:
                    r = self.session.get(self.api_url, params=params, timeout=self.timeout)
            except (requests.ConnectionError, requests.Timeout) as e:
                last = f"{type(e).__name__}"
                self._log(f"    network problem ({last}), retry {attempt}/{self.max_attempts}")
                self._backoff(attempt)
                continue
            if r.status_code in (429, 500, 502, 503, 504):
                last = f"HTTP {r.status_code}"
                retry_after = r.headers.get("Retry-After")
                self._backoff(attempt, int(retry_after) if retry_after and retry_after.isdigit() else None)
                continue
            if r.status_code >= 400:
                raise WikiError(f"HTTP {r.status_code} from the wiki", code=f"http{r.status_code}")
            try:
                data = r.json()
            except ValueError:
                last = "non-JSON response"   # login portal / WAF / proxy error page
                self._backoff(attempt)
                continue
            err = data.get("error") if isinstance(data, dict) else None
            if err and err.get("code") in TRANSIENT_ERRORS and attempt < self.max_attempts:
                last = err.get("code")
                retry_after = r.headers.get("Retry-After")
                self._backoff(attempt, int(retry_after) if retry_after and retry_after.isdigit() else None)
                continue
            return data
        raise WikiError(f"gave up after {self.max_attempts} attempts ({last})", code="network")

    # ------------------------------------------------------------------
    # authentication
    # ------------------------------------------------------------------

    def _get_password(self):
        if self._password is None and self._password_provider is not None:
            self._password = self._password_provider()
        if not self._password:
            raise LoginError("no password available for (re-)login")
        return self._password

    def login(self):
        """Log in with clientlogin. Raises LoginError (without secrets)."""
        data = self._request({"action": "query", "meta": "tokens", "type": "login"}, post=False)
        try:
            login_token = data["query"]["tokens"]["logintoken"]
        except (KeyError, TypeError):
            raise LoginError("could not obtain a login token", data=data)

        result = self._request({
            "action": "clientlogin",
            "username": self.username,
            "password": self._get_password(),
            "loginreturnurl": self.api_url.rsplit("/", 1)[0] + "/",
            "rememberMe": "1",
            "logintoken": login_token,
        })
        res = result.get("clientlogin", {})
        if res.get("status") != "PASS":
            # message only; the request (which holds the password) is never logged
            raise LoginError(
                f"login failed: status={res.get('status')} {res.get('messagecode', '')} {res.get('message', '')}".strip(),
                code=res.get("messagecode"),
            )
        self._csrf = None
        self.stats["logins"] += 1
        name = self.whoami()
        if name != res.get("username", name):
            raise LoginError("logged in as a different user than expected")
        return name

    def whoami(self):
        data = self._request({"action": "query", "meta": "userinfo"}, post=False)
        info = data.get("query", {}).get("userinfo", {})
        return None if info.get("anon") else info.get("name")

    def csrf_token(self, force=False):
        if self._csrf and not force:
            return self._csrf
        data = self._request({"action": "query", "meta": "tokens", "type": "csrf"}, post=False)
        try:
            tok = data["query"]["tokens"]["csrftoken"]
        except (KeyError, TypeError):
            raise WikiError("could not obtain a csrf token", data=data)
        if tok == "+\\":
            # MediaWiki hands anonymous sessions this placeholder token; using it
            # produces "badtoken". It means the login is gone.
            self._csrf = None
            raise NotLoggedIn("session is not logged in (anonymous csrf token)")
        self._csrf = tok
        self.stats["token_refreshes"] += 1
        return tok

    def ensure_logged_in(self):
        if self.whoami() is None:
            self.login()

    # ------------------------------------------------------------------
    # reading
    # ------------------------------------------------------------------

    def get_pages(self, titles, batch=10):
        """{title_as_requested: {"exists": bool, "content": str, "user": str,
        "revid": int, "timestamp": str}} (works without login)."""
        out = {}
        titles = list(titles)
        for i in range(0, len(titles), batch):
            chunk = titles[i:i + batch]
            data = self._request({
                "action": "query", "prop": "revisions", "rvprop": "ids|user|timestamp|content",
                "rvslots": "main", "titles": "|".join(chunk),
            })
            q = data.get("query", {})
            norm = {n["from"]: n["to"] for n in q.get("normalized", [])}
            pages = {p["title"]: p for p in q.get("pages", [])}
            for t in chunk:
                p = pages.get(norm.get(t, t))
                if not p or p.get("missing"):
                    out[t] = {"exists": False}
                    continue
                rev = (p.get("revisions") or [{}])[0]
                out[t] = {
                    "exists": True,
                    "content": rev.get("slots", {}).get("main", {}).get("content", ""),
                    "user": rev.get("user", ""),
                    "revid": rev.get("revid", 0),
                    "timestamp": rev.get("timestamp", ""),
                }
        return out

    def verify_saved(self, title, expected_text):
        """True if the live page text equals what we meant to save."""
        page = self.get_pages([title])[title]
        return bool(page.get("exists")) and \
            normalize_for_compare(page["content"]) == normalize_for_compare(expected_text)

    # ------------------------------------------------------------------
    # writing
    # ------------------------------------------------------------------

    def edit(self, title, text, summary, *, createonly=False, nocreate=False, minor=False, baserevid=None):
        """Create or update a page. Recovers from token / session problems.
        Never raises for API-level failures: inspect EditResult.
        baserevid: revision the new text is based on; if somebody edited the page
        since, MediaWiki answers `editconflict` instead of overwriting their change."""
        recovered = []
        token_failures = 0
        for attempt in range(1, self.max_attempts + 1):
            try:
                token = self.csrf_token()
            except NotLoggedIn:
                recovered.append("notloggedin")
                self._relogin()
                continue
            except WikiError as e:
                return EditResult("failed", e.code or "token", str(e), attempts=attempt, retried=recovered)

            params = {
                "action": "edit",
                "title": title,
                "text": text,
                "summary": summary,
                "assert": "user",
                "maxlag": str(self.maxlag),
                "watchlist": "nochange",
            }
            if createonly:
                params["createonly"] = "1"
            if nocreate:
                params["nocreate"] = "1"
            if minor:
                params["minor"] = "1"
            if baserevid:
                params["baserevid"] = str(baserevid)
            params["token"] = token          # LAST, after the text

            try:
                data = self._request(params)
            except WikiError as e:
                return EditResult("failed", e.code or "network", str(e), attempts=attempt, retried=recovered)

            err = data.get("error")
            if err:
                code = err.get("code", "unknown")
                info = err.get("info", "")
                if code in TOKEN_ERRORS:
                    token_failures += 1
                    recovered.append(code)
                    self._csrf = None
                    if token_failures >= 2:          # a fresh token also failed -> session is bad
                        self._relogin()
                    continue
                if code in SESSION_ERRORS:
                    recovered.append(code)
                    self._csrf = None
                    self._relogin()
                    continue
                if code == "articleexists" and createonly and self._saved_by_us(title, text):
                    # an earlier attempt of THIS call was saved but its reply was lost
                    # (timeout) and the retry then found the page: that is a success
                    return EditResult("saved", attempts=attempt, retried=recovered + ["lost-reply"])
                return EditResult("failed", code, info, attempts=attempt, retried=recovered)

            edit = data.get("edit", {})
            if edit.get("result") == "Success":
                status = "nochange" if edit.get("nochange") else "saved"
                return EditResult(status, revid=edit.get("newrevid") or edit.get("oldrevid") or 0,
                                  attempts=attempt, retried=recovered)
            if "captcha" in edit:
                return EditResult("failed", "captcha", "the wiki requires a CAPTCHA for this edit",
                                  attempts=attempt, retried=recovered)
            return EditResult("failed", edit.get("result", "unknown"),
                              str(edit.get("info") or edit.get("spamblacklist") or "unexpected response")[:200],
                              attempts=attempt, retried=recovered)

        return EditResult("failed", "badtoken",
                          "still invalid after refreshing the token and logging in again",
                          attempts=self.max_attempts, retried=recovered)

    def upload_file(self, filename, content, comment, text):
        """Upload a file (bytes) to File:<filename>. Same token/session recovery as
        edit(). Returns EditResult (status "saved" / "failed")."""
        recovered = []
        token_failures = 0
        for attempt in range(1, self.max_attempts + 1):
            try:
                token = self.csrf_token()
            except NotLoggedIn:
                recovered.append("notloggedin")
                self._relogin()
                continue
            fields = {
                "format": "json", "formatversion": "2", "action": "upload", "filename": filename,
                # NOTE: no "ignorewarnings": MediaWiki boolean parameters are TRUE whenever they are
                # present, even as "0", which would silently overwrite an existing file
                "comment": comment, "text": text, "assert": "user",
                "token": token,
            }
            try:
                r = self.session.post(self.api_url, data=fields, files={"file": (filename, content)},
                                      timeout=self.timeout)
                data = r.json()
            except (requests.ConnectionError, requests.Timeout, ValueError) as e:
                self._backoff(attempt)
                recovered.append(type(e).__name__)
                continue
            err = data.get("error")
            if err:
                code = err.get("code", "unknown")
                if code in TOKEN_ERRORS:
                    token_failures += 1
                    recovered.append(code)
                    self._csrf = None
                    if token_failures >= 2:
                        self._relogin()
                    continue
                if code in SESSION_ERRORS:
                    recovered.append(code)
                    self._csrf = None
                    self._relogin()
                    continue
                return EditResult("failed", code, err.get("info", ""), attempts=attempt, retried=recovered)
            up = data.get("upload", {})
            if up.get("result") == "Success":
                return EditResult("saved", attempts=attempt, retried=recovered)
            if up.get("result") == "Warning":
                return EditResult("failed", "warning", ", ".join(up.get("warnings", {}).keys()),
                                  attempts=attempt, retried=recovered)
            return EditResult("failed", up.get("result", "unknown"), str(up)[:200], attempts=attempt, retried=recovered)
        return EditResult("failed", "badtoken", "still invalid after refreshing the token and logging in again",
                          attempts=self.max_attempts, retried=recovered)

    def _saved_by_us(self, title, text):
        try:
            page = self.get_pages([title])[title]
        except WikiError:
            return False
        return bool(page.get("exists")) and page.get("user") == self.username and \
            normalize_for_compare(page["content"]) == normalize_for_compare(text)

    def _relogin(self):
        """Log in again. A LoginError (wrong password, 2FA, blocked account)
        is not recoverable by retrying, so it propagates to the caller."""
        self._log("    session/token problem -> logging in again")
        self.login()
