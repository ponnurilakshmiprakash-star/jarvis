"""JARVIS on the phone: a small web app the laptop serves, installed on the phone's home screen.

The page (phone_app.html) is served on 127.0.0.1 only, and reaches the phone through the debugging link (`adb
reverse`): on the phone it is http://localhost:47660, which Chrome trusts with the microphone, and nothing is opened
to the Wi-Fi. Tap the orb and talk (the phone's own speech recognition), or type; JARVIS answers on the phone in its
own voice, not out loud on the laptop. Yes/no questions ("tap Send on your phone?", "say stop to cancel") come to the
phone as buttons. A key (data/phone_app_key.txt) is needed for every request, so other apps on the phone can't use it.
Works while the phone is on the same Wi-Fi as the laptop; the Telegram bot covers everywhere else.
"""
from __future__ import annotations

import io
import json
import secrets
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlparse

from settings import env, log

ROOT = Path(__file__).resolve().parent
PAGE = ROOT / "phone_app.html"
KEY_FILE = ROOT / "data" / "phone_app_key.txt"
PORT = int(env("JARVIS_PHONE_APP_PORT", "47660") or 47660)
WAIT = 20.0  # seconds an /ask or /poll waits for news before answering "still working"


class Request:
    """One request from the phone, from the words to JARVIS's answer."""

    def __init__(self, text: str):
        self.id = uuid.uuid4().hex[:12]
        self.text = text
        self.reply: str | None = None
        self.question: dict | None = None   # {"qid", "text", "kind": "yesno" | "last_chance", "seconds"}
        self.answer: bool | None = None
        self.answered = threading.Event()
        self.changed = threading.Condition()
        self.created = time.time()

    def state(self) -> dict:
        if self.reply is not None:
            return {"id": self.id, "state": "done", "reply": self.reply}
        if self.question is not None:
            return {"id": self.id, "state": "question", "question": self.question}
        return {"id": self.id, "state": "working"}

    def notify(self):
        with self.changed:
            self.changed.notify_all()

    def wait(self, seconds: float, seen: str) -> dict:
        """The state, once it differs from `seen` (or after `seconds`)."""
        end = time.time() + seconds
        with self.changed:
            while self._key() == seen and time.time() < end:
                self.changed.wait(max(0.05, end - time.time()))
        return self.state()

    def _key(self) -> str:
        return "done" if self.reply is not None else f"q:{self.question['qid']}" if self.question else "working"


def _key() -> str:
    try:
        key = KEY_FILE.read_text(encoding="utf-8").strip()
        if len(key) >= 16:
            return key
    except OSError:
        pass
    key = secrets.token_urlsafe(18)
    KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    KEY_FILE.write_text(key, encoding="utf-8")
    return key


_ICONS: dict[int, bytes] = {}


def icon(size: int) -> bytes:
    """A gold JARVIS orb, drawn once (PNG: what phones want for home-screen icons)."""
    if size not in _ICONS:
        from PIL import Image, ImageDraw
        img = Image.new("RGB", (size, size), (5, 7, 13))
        d = ImageDraw.Draw(img)
        for i in range(12, 0, -1):  # a soft glow
            r = size * (0.18 + 0.022 * i)
            shade = int(255 * (1 - i / 13) ** 2)
            d.ellipse((size / 2 - r, size / 2 - r, size / 2 + r, size / 2 + r),
                      fill=(shade, int(shade * 0.71), int(shade * 0.15)))
        r = size * 0.2
        d.ellipse((size / 2 - r, size / 2 - r, size / 2 + r, size / 2 + r), fill=(255, 182, 39))
        r2 = size * 0.31
        d.ellipse((size / 2 - r2, size / 2 - r2, size / 2 + r2, size / 2 + r2), outline=(255, 182, 39),
                  width=max(2, size // 48))
        buf = io.BytesIO()
        img.save(buf, "PNG")
        _ICONS[size] = buf.getvalue()
    return _ICONS[size]


MANIFEST = {"name": "J.A.R.V.I.S.", "short_name": "JARVIS", "start_url": "/", "scope": "/", "display": "standalone",
            "background_color": "#05070d", "theme_color": "#05070d", "orientation": "portrait",
            "icons": [{"src": "/icon-192.png", "sizes": "192x192", "type": "image/png"},
                      {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"}]}
SERVICE_WORKER = "self.addEventListener('install', e => self.skipWaiting());\n" \
                 "self.addEventListener('fetch', e => {});\n"


def open_on_phone() -> str:
    """`python jarvis.py --phone-app`: open the app in Chrome on the phone, with its key, ready to install."""
    import phone
    if PORT not in phone.REVERSE_PORTS:
        phone.REVERSE_PORTS.append(PORT)
    try:
        serial = phone.connect()
        phone._reverse(serial)
        url = f"http://localhost:{PORT}/?k={_key()}"
        phone.adb("-s", serial, "shell", "am", "start", "-a", "android.intent.action.VIEW", "-d", f"'{url}'",
                  "com.android.chrome", timeout=15)
    except phone.PhoneError as e:
        return str(e)
    return ("Opened the JARVIS app in Chrome on your phone. To keep it: tap ⋮ (top right) > Add to Home screen "
            "(or Install app). JARVIS must be running on the laptop for it to answer.")


class PhoneApp:
    """The server, and the bridge to the running JARVIS: submit(text, origin) queues a request for the brain;
    the app calls deliver() with the answer and ask() for yes/no questions."""

    def __init__(self, submit: Callable[[str, str], None]):
        self.submit = submit
        self.key = _key()
        self.requests: dict[str, Request] = {}
        self.lock = threading.Lock()
        self.server: ThreadingHTTPServer | None = None

    @property
    def link(self) -> str:
        return f"http://localhost:{PORT}/?k={self.key}"

    # ---------- the app's side
    def start(self) -> bool:
        app = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):  # (requests aren't logged: they hold the owner's words)
                pass

            def do_GET(self):
                app._get(self)

            def do_POST(self):
                app._post(self)

        try:
            self.server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
        except OSError as e:
            log.warning("phone app: can't listen on port %d (%s)", PORT, e)
            return False
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, name="phone-app", daemon=True).start()
        log.info("phone app: serving on 127.0.0.1:%d", PORT)
        return True

    def stop(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.server = None

    def deliver(self, rid: str, reply: str):
        req = self.requests.get(rid)
        if req is not None:
            req.question = None
            req.reply = reply or "(no answer)"
            req.notify()

    def ask(self, rid: str, text: str, kind: str = "yesno", seconds: float = 120) -> bool | None:
        """Put a question to the phone and wait: True/False, or None if nobody answered in time."""
        req = self.requests.get(rid)
        if req is None:
            return None
        req.answer = None
        req.answered.clear()
        req.question = {"qid": uuid.uuid4().hex[:8], "text": text, "kind": kind, "seconds": int(seconds)}
        req.notify()
        req.answered.wait(seconds)
        req.question = None
        req.notify()
        return req.answer

    # ---------- HTTP
    def _authorised(self, h: BaseHTTPRequestHandler, query: dict) -> bool:
        given = h.headers.get("X-Jarvis-Key") or (query.get("k") or [""])[0]
        return secrets.compare_digest(given.encode(), self.key.encode())

    def _send(self, h: BaseHTTPRequestHandler, status: int, body: bytes, ctype: str, cache: bool = False):
        h.send_response(status)
        h.send_header("Content-Type", ctype)
        h.send_header("Content-Length", str(len(body)))
        h.send_header("Cache-Control", "max-age=86400" if cache else "no-store")
        h.end_headers()
        h.wfile.write(body)

    def _json(self, h, data: dict, status: int = 200):
        self._send(h, status, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json")

    def _get(self, h: BaseHTTPRequestHandler):
        url = urlparse(h.path)
        query = parse_qs(url.query)
        try:
            if url.path in ("/", "/index.html"):
                return self._send(h, 200, PAGE.read_bytes(), "text/html; charset=utf-8")
            if url.path == "/manifest.webmanifest":
                return self._send(h, 200, json.dumps(MANIFEST).encode(), "application/manifest+json", cache=True)
            if url.path == "/sw.js":
                return self._send(h, 200, SERVICE_WORKER.encode(), "text/javascript")
            if url.path in ("/icon-192.png", "/icon-512.png"):
                return self._send(h, 200, icon(int(url.path[6:9])), "image/png", cache=True)
            if not self._authorised(h, query):
                return self._json(h, {"error": "This phone isn't allowed: open the link JARVIS gave you."}, 403)
            if url.path == "/poll":
                req = self.requests.get((query.get("id") or [""])[0])
                if req is None:
                    return self._json(h, {"error": "unknown request"}, 404)
                return self._json(h, req.wait(WAIT, (query.get("seen") or [""])[0]))
            if url.path == "/tts":
                return self._tts(h, (query.get("text") or [""])[0])
            if url.path == "/hello":
                return self._json(h, {"ok": True})
            return self._json(h, {"error": "not found"}, 404)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _post(self, h: BaseHTTPRequestHandler):
        url = urlparse(h.path)
        try:
            if not self._authorised(h, parse_qs(url.query)):
                return self._json(h, {"error": "This phone isn't allowed: open the link JARVIS gave you."}, 403)
            length = min(int(h.headers.get("Content-Length") or 0), 20000)
            try:
                data = json.loads(h.rfile.read(length) or b"{}")
            except ValueError:
                return self._json(h, {"error": "bad request"}, 400)
            if url.path == "/ask":
                text = str(data.get("text", "")).strip()[:2000]
                if not text:
                    return self._json(h, {"error": "empty"}, 400)
                req = Request(text)
                with self.lock:
                    self.requests = {k: r for k, r in self.requests.items() if time.time() - r.created < 3600}
                    self.requests[req.id] = req
                self.submit(text, f"phone_app:{req.id}")
                return self._json(h, req.wait(WAIT, "working"))
            if url.path == "/answer":
                req = self.requests.get(str(data.get("id", "")))
                if req is None or not req.question or req.question["qid"] != data.get("qid"):
                    return self._json(h, {"error": "that question has gone"}, 409)
                req.answer = bool(data.get("yes"))
                req.answered.set()
                return self._json(h, {"ok": True})
            return self._json(h, {"error": "not found"}, 404)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _tts(self, h: BaseHTTPRequestHandler, text: str):
        """The answer in JARVIS's own voice (an mp3), so the phone sounds like the laptop."""
        text = text.strip()[:1500]
        if not text:
            return self._json(h, {"error": "empty"}, 400)
        try:
            import voice
            path = voice._edge_synth(text)  # (edge-tts escapes the text itself)
            try:
                audio = path.read_bytes()
            finally:
                path.unlink(missing_ok=True)
        except Exception as e:  # the page falls back to the phone's own voice
            log.info("phone app: no neural voice (%s)", e)
            return self._json(h, {"error": "no voice"}, 503)
        return self._send(h, 200, audio, "audio/mpeg")
