"""Clipboard history: the last 30 pieces of text you copied, so "what did I copy earlier?", "copy the link from
before again" or "find the address I copied" work.

Kept in memory only (gone when JARVIS closes), never written to disk or the log. Anything a password manager marks
as private (the standard Windows "don't keep this in clipboard history" flags), anything copied from a password
manager, and text that looks like a password or one-time code is skipped.
"""
from __future__ import annotations

import collections
import ctypes
import re
import threading
import time

from settings import env, log

MAX_ITEMS = int(env("JARVIS_CLIPBOARD_ITEMS", "30") or 30)
ENABLED = env("JARVIS_CLIPBOARD_HISTORY", "on").lower() not in ("off", "0", "no")
PASSWORD_APPS = {"keepass", "keepassxc", "bitwarden", "1password", "lastpass", "dashlane", "enpass", "nordpass",
                 "protonpass", "roboform", "keeper", "authy", "winauth"}
_SECRET = re.compile(r"^(?=.*[A-Za-z])(?=.*\d)(?=.*[^\w\s])\S{8,64}$")  # mixed letters, digits, symbols, no spaces
_OTP = re.compile(r"^\d{4,8}$")
_URLISH = re.compile(r"^(?:https?://|www\.|[\w.-]+@[\w-]+\.)|[\\/]{1,2}[\w-]+[\\/]")


def _looks_secret(text: str) -> bool:
    t = text.strip()
    return bool(_OTP.match(t) or (_SECRET.match(t) and not _URLISH.search(t)))


class ClipboardHistory:
    def __init__(self):
        self.items: collections.deque[dict] = collections.deque(maxlen=MAX_ITEMS)
        self._stop = threading.Event()
        self._last_seq = 0
        self._ignore_next = ""  # text JARVIS put there itself
        self.paused_until = 0.0  # JARVIS is using the clipboard itself (rewriting selected text): don't keep it

    def start(self):
        if ENABLED:
            threading.Thread(target=self._loop, name="clipboard", daemon=True).start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        user32 = ctypes.windll.user32
        self._last_seq = user32.GetClipboardSequenceNumber()
        while not self._stop.wait(0.7):
            try:
                seq = user32.GetClipboardSequenceNumber()
                if seq != self._last_seq:
                    self._last_seq = seq
                    self._capture()
            except Exception:
                log.debug("clipboard history: read failed", exc_info=True)

    def pause(self, seconds: float):
        self.paused_until = time.time() + seconds

    def _capture(self):
        if time.time() < self.paused_until:
            return
        import win32clipboard as wc
        text = None
        for _ in range(5):  # another app may hold the clipboard for a moment
            try:
                wc.OpenClipboard()
                break
            except Exception:
                time.sleep(0.1)
        else:
            return
        try:
            for name in ("ExcludeClipboardContentFromMonitorProcessing", "Clipboard Viewer Ignore"):
                if wc.IsClipboardFormatAvailable(wc.RegisterClipboardFormat(name)):
                    return  # a password manager (or similar) asked for this not to be kept
            fmt = wc.RegisterClipboardFormat("CanIncludeInClipboardHistory")
            if wc.IsClipboardFormatAvailable(fmt):
                try:
                    flag = wc.GetClipboardData(fmt)
                    if (int.from_bytes(flag[:4], "little") if isinstance(flag, (bytes, bytearray)) else int(flag)) == 0:
                        return
                except Exception:
                    return
            if wc.IsClipboardFormatAvailable(wc.CF_UNICODETEXT):
                text = wc.GetClipboardData(wc.CF_UNICODETEXT)
        finally:
            wc.CloseClipboard()
        if not text or not text.strip():
            return
        if text == self._ignore_next:
            self._ignore_next = ""
            return
        app = self._source_app()
        if app in PASSWORD_APPS or _looks_secret(text):
            return
        self.items = collections.deque((i for i in self.items if i["text"] != text), maxlen=MAX_ITEMS)
        self.items.append({"text": text[:20000], "t": time.time(), "app": app})

    @staticmethod
    def _source_app() -> str:
        try:
            from wellbeing import _foreground
            return _foreground()[0]
        except Exception:
            return ""

    # ----- for the tool -----
    def _numbered(self) -> list[dict]:
        return list(reversed(self.items))  # 1 = most recent

    def history(self, query: str = "", limit: int = 10) -> str:
        if not ENABLED:
            return "Clipboard history is off (JARVIS_CLIPBOARD_HISTORY=off)."
        items = self._numbered()
        if not items:
            return "Nothing in the clipboard history yet (it starts when JARVIS starts, and is kept only until it closes)."
        rows = [(n, i) for n, i in enumerate(items, 1)]
        if query:
            words = query.lower().split()
            rows = [(n, i) for n, i in rows if all(w in i["text"].lower() for w in words)]
            if not rows:
                return f"Nothing copied matches '{query}'."
        out = []
        for n, i in rows[:max(1, min(int(limit or 10), MAX_ITEMS))]:
            ago = int((time.time() - i["t"]) / 60)
            when = "just now" if ago < 1 else f"{ago} min ago" if ago < 60 else f"{ago // 60} h ago"
            text = " ".join(i["text"].split())
            out.append(f"#{n} ({when}{', from ' + i['app'] if i['app'] else ''}): "
                       f"{text[:300] + '…' if len(text) > 300 else text}")
        return "Clipboard history (newest first):\n" + "\n".join(out)

    def restore(self, number: int = 0, query: str = "") -> str:
        import pyperclip
        items = self._numbered()
        item = None
        if query:
            words = query.lower().split()
            item = next((i for i in items if all(w in i["text"].lower() for w in words)), None)
        elif number:
            item = items[int(number) - 1] if 0 < int(number) <= len(items) else None
        if not item:
            return "There's no such item in the clipboard history."
        self._ignore_next = ""  # restoring moves it to the top as a fresh copy
        pyperclip.copy(item["text"])
        short = " ".join(item["text"].split())
        return f"Copied back to the clipboard: {short[:120]}{'…' if len(short) > 120 else ''}"

    def clear(self) -> str:
        self.items.clear()
        return "Cleared the clipboard history."


HISTORY = ClipboardHistory()
