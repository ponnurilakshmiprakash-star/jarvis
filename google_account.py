"""Google sign-in for Gmail and Google Calendar (read-only), without app passwords.

JARVIS uses your own Google Cloud "Desktop app" client (free, about 5 minutes to make once; see README > Email and
calendar). Saying "connect my Google account" opens Google's normal sign-in page in your browser: you sign in there
(JARVIS never sees your password) and allow read-only access to Gmail and Calendar. Google then hands JARVIS a
sign-in token, which is kept in data/google_token.json, encrypted with your Windows login (DPAPI), so it is useless
on any other PC or user account.

Scopes: gmail.readonly and calendar.readonly. JARVIS can't send, delete, label or mark anything.
"Disconnect my Google account" revokes the token at Google and deletes it here.

Run `python google_account.py` to connect from a terminal.
"""
from __future__ import annotations

import base64
import hashlib
import http.server
import json
import secrets
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path
from typing import Callable

from settings import DATA, log

CLIENT_FILE = DATA / "google_client.json"
TOKEN_FILE = DATA / "google_token.json"
GMAIL_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
CALENDAR_SCOPE = "https://www.googleapis.com/auth/calendar.readonly"
SCOPES = [GMAIL_SCOPE, CALENDAR_SCOPE]
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
GMAIL_API = "https://gmail.googleapis.com/gmail/v1/users/me"
CALENDAR_API = "https://www.googleapis.com/calendar/v3"
SETUP_HINT = ("To connect Google, make a free 'Desktop app' sign-in client once: see README > Email and calendar "
              "(console.cloud.google.com > Google Auth Platform > Clients > Create client > Desktop app > download "
              "the JSON). Then say 'connect my Google account'.")

_lock = threading.Lock()
_access: tuple[str, float] = ("", 0.0)  # (access token, expiry time)
_signing_in = threading.Event()
_pending: dict = {}  # the sign-in waiting in the browser: {"url": ..., "deadline": ...}


class GoogleError(RuntimeError):
    pass


# ---------------------------------------------------------------- storage (encrypted with the Windows login)
def _protect(data: bytes) -> str:
    import win32crypt
    return base64.b64encode(win32crypt.CryptProtectData(data, "JARVIS Google sign-in", None, None, None, 0)).decode()


def _unprotect(blob: str) -> bytes:
    import win32crypt
    return win32crypt.CryptUnprotectData(base64.b64decode(blob), None, None, None, 0)[1]


def _state() -> dict:
    try:
        return json.loads(TOKEN_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def connected() -> bool:
    return bool(_state().get("refresh"))


def has(scope: str) -> bool:
    s = _state()
    return bool(s.get("refresh")) and scope in s.get("scopes", [])


def account() -> str:
    return _state().get("account", "")


# ---------------------------------------------------------------- the client (the user's own Desktop app client)
def _downloads() -> Path:
    try:
        from win32com.shell import shell, shellcon
        return Path(shell.SHGetKnownFolderPath(shellcon.FOLDERID_Downloads))
    except Exception:
        return Path.home() / "Downloads"


def _client(path: str = "") -> dict:
    """The client id/secret: data/google_client.json, or the newest client_secret_*.json in Downloads (copied)."""
    sources = [Path(path).expanduser()] if path else []
    if not path and CLIENT_FILE.exists():
        sources.append(CLIENT_FILE)
    if not path:
        try:
            sources += sorted(_downloads().glob("client_secret*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        except OSError:
            pass
    for src in sources:
        try:
            data = json.loads(src.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if "web" in data and "installed" not in data:
            raise GoogleError("That Google client is a 'Web application'. Create one of type 'Desktop app' "
                              "instead (Google Auth Platform > Clients > Create client), download its JSON and "
                              "try again.")
        info = data.get("installed") or {}
        if info.get("client_id") and info.get("client_secret"):
            if src != CLIENT_FILE:
                CLIENT_FILE.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, CLIENT_FILE)
                log.info("google: using the sign-in client from %s", src.name)
            return info
    raise GoogleError("I couldn't find your Google sign-in client file (client_secret_….json in Downloads). "
                      + SETUP_HINT)


# ---------------------------------------------------------------- HTTP
def _request(url: str, data: dict | None = None, token: str = "", params: dict | None = None) -> dict:
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params, doseq=True)
    headers = {"User-Agent": "JARVIS", "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read() or b"{}")
        except ValueError:
            err = {}
        raise GoogleError(_explain(e.code, err)) from None
    except urllib.error.URLError as e:
        raise GoogleError(f"I can't reach Google right now ({e.reason}).") from None
    return json.loads(raw or b"{}")


def _explain(code: int, err: dict) -> str:
    e = err.get("error")
    if isinstance(e, str):  # OAuth endpoint errors
        if e == "invalid_grant":
            return "invalid_grant"
        return f"Google refused the sign-in ({e}: {err.get('error_description', '')})."
    e = e or {}
    message = str(e.get("message", ""))
    if "has not been used in project" in message or "is disabled" in message or "SERVICE_DISABLED" in json.dumps(e):
        api = "gmail" if "gmail" in message.lower() else "calendar-json" if "calendar" in message.lower() else ""
        link = f" https://console.cloud.google.com/apis/library/{api}.googleapis.com" if api else ""
        return f"That Google API isn't turned on in your Google Cloud project yet: open{link} and press Enable."
    if code == 401:
        return "unauthorized"
    if code == 403 and ("insufficient" in message.lower() or "scope" in message.lower()):
        return "permission"
    return f"Google said: {message or code}"


# ---------------------------------------------------------------- tokens
def _forget_local():
    global _access
    _access = ("", 0.0)
    TOKEN_FILE.unlink(missing_ok=True)


def access_token() -> str:
    """A valid access token (refreshed when needed)."""
    global _access
    with _lock:
        if _access[0] and time.time() < _access[1] - 60:
            return _access[0]
        s = _state()
        if not s.get("refresh"):
            raise GoogleError("Your Google account isn't connected. " + SETUP_HINT)
        client = _client()
        try:
            refresh = _unprotect(s["refresh"]).decode()
        except Exception:
            _forget_local()
            raise GoogleError("I can't read the saved Google sign-in (made on another PC or Windows account?). "
                              "Say 'connect my Google account' to sign in again.") from None
        try:
            r = _request(TOKEN_URL, {"client_id": client["client_id"], "client_secret": client["client_secret"],
                                     "refresh_token": refresh, "grant_type": "refresh_token"})
        except GoogleError as e:
            if str(e) == "invalid_grant":
                _forget_local()
                raise GoogleError("The Google sign-in has expired or was revoked. Say 'connect my Google account' "
                                  "to sign in again. (If it keeps expiring after a week, open Google Auth Platform "
                                  "> Audience in your Cloud project and press 'Publish app'.)") from None
            raise
        _access = (r["access_token"], time.time() + float(r.get("expires_in", 3600)))
        return _access[0]


def api(url: str, **params) -> dict:
    """GET a Google API URL as the signed-in user."""
    global _access
    for attempt in (1, 2):
        try:
            return _request(url, token=access_token(), params=params or None)
        except GoogleError as e:
            if str(e) == "permission":
                raise GoogleError("You didn't allow that permission when signing in. Say 'connect my Google "
                                  "account' and tick both Gmail and Calendar.") from None
            if str(e) == "unauthorized" and attempt == 1:  # the access token went stale: refresh once
                _access = ("", 0.0)
                continue
            raise
    raise GoogleError("Google sign-in failed.")


# ---------------------------------------------------------------- signing in (browser + loopback redirect)
def sign_in(open_url: Callable[[str], object] = webbrowser.open, timeout: float = 300, client_file: str = "") -> str:
    """Open Google's sign-in page and wait for the user to finish. Returns a short result for the user."""
    client = _client(client_file)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(24)
    got: dict = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if "state" not in q:
                self.send_response(404)
                self.end_headers()
                return
            ok = q.get("state", [""])[0] == state and "code" in q
            if q.get("state", [""])[0] == state:
                got.update({k: v[0] for k, v in q.items()})
            text = ("JARVIS is connected to your Google account. You can close this tab." if ok else
                    "Sign-in didn't finish. You can close this tab and ask JARVIS to try again.")
            page = (f"<html><body style='font-family:Segoe UI,sans-serif;background:#0b0f14;color:#f3c66b;"
                    f"display:flex;align-items:center;justify-content:center;height:90vh'><h2>{text}</h2>"
                    f"</body></html>").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)  # only this PC can reach it
    server.timeout = 1
    redirect = f"http://127.0.0.1:{server.server_port}/"
    url = AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": client["client_id"], "redirect_uri": redirect, "response_type": "code",
        "scope": " ".join(SCOPES), "access_type": "offline", "prompt": "consent", "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256"})
    try:
        _pending.update(url=url, deadline=time.time() + timeout, open=open_url)
        open_url(url)
        while not got and time.time() < _pending["deadline"]:  # asking again reopens the page and waits longer
            server.handle_request()
    finally:
        server.server_close()
        _pending.clear()
    if not got:
        return "Google sign-in timed out (nobody finished it in the browser). Ask me again when you're ready."
    if "error" in got:
        return ("Google sign-in was cancelled." if got["error"] == "access_denied" else
                f"Google sign-in failed ({got['error']}).")
    r = _request(TOKEN_URL, {"code": got["code"], "client_id": client["client_id"],
                             "client_secret": client["client_secret"], "redirect_uri": redirect,
                             "grant_type": "authorization_code", "code_verifier": verifier})
    if not r.get("refresh_token"):
        return "Google didn't hand over a lasting sign-in. Please try again."
    granted = [s for s in SCOPES if s in r.get("scope", "").split()]
    global _access
    with _lock:
        _access = (r["access_token"], time.time() + float(r.get("expires_in", 3600)))
    who = ""
    try:
        if GMAIL_SCOPE in granted:
            who = _request(f"{GMAIL_API}/profile", token=r["access_token"]).get("emailAddress", "")
        elif CALENDAR_SCOPE in granted:
            who = _request(f"{CALENDAR_API}/calendars/primary", token=r["access_token"]).get("id", "")
    except GoogleError as e:
        log.info("google: couldn't read the account name: %s", e)
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    TOKEN_FILE.write_text(json.dumps({"refresh": _protect(r["refresh_token"].encode()), "scopes": granted,
                                      "account": who, "since": time.strftime("%Y-%m-%d %H:%M")}), encoding="utf-8")
    log.info("google: connected (%s)", ", ".join(s.rsplit("/", 1)[1] for s in granted) or "no permissions")
    parts = [n for s, n in ((GMAIL_SCOPE, "Gmail"), (CALENDAR_SCOPE, "Calendar")) if s in granted]
    missing = [n for s, n in ((GMAIL_SCOPE, "Gmail"), (CALENDAR_SCOPE, "Calendar")) if s not in granted]
    return (f"Connected to Google{' as ' + who if who else ''}: I can now read your {' and '.join(parts) or 'nothing'}"
            f" (read-only)." + (f" You didn't allow {' or '.join(missing)}; say 'connect my Google account' again to"
                                f" add it." if missing else ""))


def start_sign_in(on_done: Callable[[str], None], client_file: str = "") -> str:
    """Sign in in the background (the user takes a minute in the browser); on_done(result) when finished."""
    if _signing_in.is_set() and _pending.get("url"):  # e.g. after fixing "Access blocked" in the Cloud console
        _pending["deadline"] = time.time() + 300
        _pending["open"](_pending["url"])
        return ("I've opened Google's sign-in page again. Sign in and allow read-only Gmail and Calendar; I'll tell "
                "you when it's done.")
    _client(client_file)  # fail now, with setup help, if there's no client file

    def run():
        try:
            result = sign_in(client_file=client_file)
        except GoogleError as e:
            result = f"Google sign-in failed: {e}"
        except Exception as e:
            log.exception("google sign-in failed")
            result = f"Google sign-in failed ({type(e).__name__})."
        finally:
            _signing_in.clear()
        on_done(result)

    _signing_in.set()
    threading.Thread(target=run, name="google-sign-in", daemon=True).start()
    return ("I've opened Google's sign-in page in your browser. Sign in, then allow read-only Gmail and Calendar. "
            "Google will warn that it 'hasn't verified this app': that's because the app is your own, so choose "
            "Advanced > Go to JARVIS. I'll tell you when it's done.")


def sign_out() -> str:
    s = _state()
    if not s.get("refresh"):
        return "No Google account is connected."
    try:
        _request(REVOKE_URL, {"token": _unprotect(s["refresh"]).decode()})
    except Exception as e:
        log.info("google: revoke failed (deleting locally anyway): %s", e)
    _forget_local()
    return "Disconnected from Google: the sign-in is revoked and deleted from this laptop."


def status() -> str:
    s = _state()
    if not s.get("refresh"):
        try:
            _client()
            return "Google isn't connected yet. Say 'connect my Google account'."
        except GoogleError as e:
            return str(e)
    names = [n for sc, n in ((GMAIL_SCOPE, "Gmail"), (CALENDAR_SCOPE, "Calendar")) if sc in s.get("scopes", [])]
    return (f"Connected to Google{' as ' + s['account'] if s.get('account') else ''} since {s.get('since', '?')}: "
            f"{' and '.join(names) or 'no permissions'}, read-only.")


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        print(sign_in(client_file=sys.argv[1] if len(sys.argv) > 1 else ""))
    except GoogleError as e:
        print(e)
