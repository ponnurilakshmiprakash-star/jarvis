"""Watchers: "tell me when..." — JARVIS keeps an eye on something and speaks up once it happens.

Kinds:
  download   a download finishes (in Downloads, or a folder/file you name)
  battery    the battery reaches a level (e.g. 80, charging or draining), or 'full'
  process    an app or process exits ("tell me when the installer finishes")
  window     a window whose title contains some text appears or closes
  webpage    a web page changes, or starts/stops containing some text (checked every few minutes)
  file       a file appears or changes
Each watcher fires once and is then removed; they only inform, never act. They last until JARVIS restarts.
For repeated updates ("cricket score every 10 minutes") use a routine instead.
"""
from __future__ import annotations

import hashlib
import itertools
import threading
import time
from pathlib import Path
from typing import Callable

import psutil

from settings import log

PARTIAL = (".crdownload", ".part", ".partial", ".download", ".opdownload", ".tmp")
_ids = itertools.count(1)


class Watchers:
    def __init__(self, alert: Callable[[str], None], resolve: Callable[[str], Path],
                 fetch_text: Callable[[str], str]):
        """alert(text): tell the user. resolve(path): '~/Downloads' -> Path. fetch_text(url): readable page text."""
        self.alert = alert
        self.resolve = resolve
        self.fetch_text = fetch_text
        self.items: dict[int, dict] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        threading.Thread(target=self._loop, name="watchers", daemon=True).start()

    def stop(self):
        self._stop.set()

    # ---------- adding ----------
    def add(self, kind: str, target: str = "", value: str = "", interval_minutes: float = 5) -> str:
        kind = kind.lower().strip()
        w = {"id": next(_ids), "kind": kind, "target": target.strip(), "value": str(value or "").strip(),
             "since": time.time(), "next": 0.0, "interval": max(1.0, float(interval_minutes or 5)) * 60}
        try:
            text = getattr(self, f"_setup_{kind}")(w)
        except AttributeError:
            return f"Unknown watcher kind '{kind}'. Use download, battery, process, window, webpage or file."
        except ValueError as e:
            return str(e)
        with self._lock:
            self.items[w["id"]] = w
        log.info("watcher #%d: %s", w["id"], w["what"])
        return f"Watching (#{w['id']}): {text}"

    def list(self) -> str:
        with self._lock:
            items = list(self.items.values())
        if not items:
            return "Nothing is being watched."
        return "\n".join(f"#{w['id']}: {w['what']} (for {int((time.time() - w['since']) / 60)} min)" for w in items)

    def cancel(self, watch_id: int | str) -> str:
        with self._lock:
            if str(watch_id).lower() == "all":
                n = len(self.items)
                self.items.clear()
                return f"Stopped {n} watcher(s)."
            w = self.items.pop(int(str(watch_id).lstrip("#")), None)
        return f"Stopped watching: {w['what']}." if w else f"No watcher #{watch_id}."

    # ---------- per kind: set up (validate, remember the starting state) and check ----------
    def _setup_download(self, w):
        folder = self.resolve(w["target"] or "~/Downloads")
        if not folder.exists():
            raise ValueError(f"No such folder or file: {folder}")
        w["path"] = folder
        w["seen_partial"] = bool(self._partials(folder))
        w["start_files"] = {p.name for p in folder.iterdir()} if folder.is_dir() else set()
        w["what"] = f"the download in {folder.name} finishing"
        return (f"I'll tell you when the download in {folder.name} finishes." if w["seen_partial"] else
                f"No download is running in {folder.name} yet; I'll tell you when the next one finishes.")

    def _partials(self, folder: Path) -> list[Path]:
        if folder.is_file():
            return [folder] if folder.suffix.lower() in PARTIAL else []
        try:
            return [p for p in folder.iterdir() if p.suffix.lower() in PARTIAL]
        except OSError:
            return []

    def _check_download(self, w):
        parts = self._partials(w["path"])
        if parts:
            w["seen_partial"], w["quiet"] = True, 0
            return None
        if not w["seen_partial"]:
            if w["path"].is_dir():  # a small download can come and go between checks
                new = {p.name for p in w["path"].iterdir()} - w["start_files"]
                if new:
                    return f"Your download finished: {sorted(new)[0]}."
            return None
        w["quiet"] = w.get("quiet", 0) + 1
        if w["quiet"] < 2:  # make sure it's really done (not renaming between parts)
            return None
        newest = max((p for p in w["path"].iterdir() if p.is_file()), key=lambda p: p.stat().st_mtime, default=None) \
            if w["path"].is_dir() else w["path"]
        return f"Your download finished{': ' + newest.name if newest else ''}."

    def _setup_battery(self, w):
        b = psutil.sensors_battery()
        if b is None:
            raise ValueError("This PC has no battery.")
        v = w["value"].lower().rstrip("%").strip() or "100"
        level = 100 if v in ("full", "100", "charged", "fully charged") else int(float(v))
        if not 1 <= level <= 100:
            raise ValueError("Give a battery level between 1 and 100.")
        w["level"], w["up"] = level, level >= b.percent
        w["what"] = f"battery reaching {level}%"
        return f"I'll tell you when the battery {'reaches' if w['up'] else 'drops to'} {level}% (now {b.percent:.0f}%)."

    def _check_battery(self, w):
        b = psutil.sensors_battery()
        if b is None:
            return None
        if (w["up"] and b.percent >= w["level"]) or (not w["up"] and b.percent <= w["level"]):
            note = " You can unplug the charger." if w["up"] and b.power_plugged else ""
            return f"The battery is at {b.percent:.0f}%.{note}"
        return None

    def _procs(self, name: str) -> list[int]:
        n = name.lower().removesuffix(".exe")
        return [p.pid for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower().removesuffix(".exe") == n
                or n in (p.info["name"] or "").lower()]

    def _setup_process(self, w):
        if not w["target"]:
            raise ValueError("Which app or process should I watch?")
        pids = self._procs(w["target"])
        if not pids:
            raise ValueError(f"No process called '{w['target']}' is running.")
        w["pids"] = set(pids)
        w["what"] = f"{w['target']} closing"
        return f"I'll tell you when {w['target']} finishes ({len(pids)} process{'es' if len(pids) > 1 else ''})."

    def _check_process(self, w):
        alive = {pid for pid in w["pids"] if psutil.pid_exists(pid)}
        return None if alive else f"{w['target']} has finished."

    def _titles(self) -> list[str]:
        import pygetwindow as gw
        return [t for t in gw.getAllTitles() if t.strip()]

    def _setup_window(self, w):
        if not w["target"]:
            raise ValueError("Which window should I watch for?")
        t = w["target"].lower()
        w["present"] = any(t in title.lower() for title in self._titles())
        w["what"] = f"a window '{w['target']}' {'closing' if w['present'] else 'appearing'}"
        return f"I'll tell you when the '{w['target']}' window {'closes' if w['present'] else 'appears'}."

    def _check_window(self, w):
        t = w["target"].lower()
        present = any(t in title.lower() for title in self._titles())
        if present != w["present"]:
            return f"The '{w['target']}' window has {'opened' if present else 'closed'}."
        return None

    def _setup_webpage(self, w):
        url = w["target"]
        if not url.startswith(("http://", "https://")):
            raise ValueError("Give the page's full address (https://...).")
        text = self.fetch_text(url)
        w["hash"] = hashlib.sha1(text.encode()).hexdigest()
        if w["value"]:
            w["had"] = w["value"].lower() in text.lower()
            w["what"] = f"'{w['value']}' {'disappearing from' if w['had'] else 'appearing on'} {url}"
        else:
            w["what"] = f"changes to {url}"
        w["next"] = time.time() + w["interval"]
        return f"I'll check {url} every {w['interval'] / 60:.0f} minutes and tell you when " + (
            f"'{w['value']}' {'disappears' if w['had'] else 'appears'}." if w["value"] else "it changes.")

    def _check_webpage(self, w):
        try:
            text = self.fetch_text(w["target"])
        except Exception as e:
            log.info("watcher page fetch failed: %s", e)
            return None
        if w["value"]:
            has = w["value"].lower() in text.lower()
            if has != w["had"]:
                return f"'{w['value']}' {'is now on' if has else 'is gone from'} {w['target']}."
            return None
        if hashlib.sha1(text.encode()).hexdigest() != w["hash"]:
            return f"The page {w['target']} has changed."
        return None

    def _setup_file(self, w):
        p = self.resolve(w["target"])
        w["path"] = p
        w["stamp"] = p.stat().st_mtime if p.exists() else None
        w["what"] = f"{p.name} {'changing' if w['stamp'] else 'appearing'}"
        return f"I'll tell you when {p.name} {'changes' if w['stamp'] else 'appears'}."

    def _check_file(self, w):
        p = w["path"]
        stamp = p.stat().st_mtime if p.exists() else None
        if stamp != w["stamp"] and stamp is not None:
            return f"{p.name} has {'changed' if w['stamp'] else 'appeared'}."
        return None

    # ---------- loop ----------
    def _loop(self):
        while not self._stop.wait(5):
            with self._lock:
                items = list(self.items.values())
            now = time.time()
            for w in items:
                if now < w["next"]:
                    continue
                if w["kind"] == "webpage":
                    w["next"] = now + w["interval"]
                try:
                    message = getattr(self, f"_check_{w['kind']}")(w)
                except Exception:
                    log.exception("watcher #%d failed", w["id"])
                    continue
                if message:
                    with self._lock:
                        self.items.pop(w["id"], None)
                    log.info("watcher #%d fired", w["id"])
                    self.alert(message)
