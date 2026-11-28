"""Instant shortcuts: a few everyday spoken or typed commands done at once, without asking the AI (each saves the
2-4 s an AI round trip takes).

Only whole, unambiguous commands match: "open Notepad", "open YouTube", "close Chrome", "volume 30", "volume up",
"mute", "pause the music", "next song", "what time is it". Anything longer or less clear ("open Notepad and type
hello", "open my homework", "close it", "next") goes to the AI as before, and so does a shortcut that can't be done
here (an app that isn't installed). Voices that aren't the owner's and conversation mode (no wake word) never use
them. JARVIS_SHORTCUTS=off turns them off.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass

import settings
import tools
from settings import env, log

ENABLED = env("JARVIS_SHORTCUTS", "on").lower() not in ("0", "off", "no", "false")


@dataclass
class Shortcut:
    kind: str            # open | site | close | volume | volume_step | mute | pause | resume | next | previous | time |
    #                      date | phone_open
    value: str | int = ""


@dataclass
class Result:
    reply: str           # shown, and spoken if `speak`
    tool: str = ""       # the tool it stands in for (the AI's history and the archive see it)
    speak: bool = True   # media keys and mute: a sound, not words over the music (or into a muted speaker)


# ---------------------------------------------------------------------------------------------------- matching
_LEAD = re.compile(r"^(?:(?:hey|ok|okay|hi)\s+)?(?:jarvis\W*\s*)?(?:please\s+)?"
                   r"(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?)?")
_TAIL = re.compile(r"\s+(?:please|for me|now|right now|jarvis|thanks|thank you)$")
_END = re.compile(r"[\s.!?,;:]+$")


def _clean(text: str) -> str:
    t = re.sub(r"\s+", " ", (text or "").lower().replace("’", "'")).strip()
    while True:
        before = t
        t = _END.sub("", _TAIL.sub("", _END.sub("", _LEAD.sub("", t)))).strip(" ,")
        if t == before:
            return t


_NAME = r"(?:the\s+|my\s+)?(?P<name>[a-z0-9][a-z0-9 .+&'-]{0,38}?)(?:\s+app(?:lication)?)?"
_OPEN = re.compile(rf"^(?:open|launch|start|run|fire up|bring up|pull up)\s+(?:up\s+)?{_NAME}$")
_PHONE_OPEN = re.compile(rf"^(?:open|launch|start)\s+(?:up\s+)?{_NAME}\s+(?:on|in)\s+(?:my\s+|the\s+)?"
                         r"(?:phone|mobile)$")
_CLOSE = re.compile(rf"^(?:close|quit|exit|kill|shut down|shut)\s+{_NAME}(?:\s+window)?$")
_VOLUME_SET = re.compile(r"^(?:(?:set|turn|put|change|make)\s+(?:the\s+)?volume\s+(?:up\s+|down\s+)?(?:to|at)\s+|"
                         r"volume\s+(?:to\s+|at\s+)?)(?P<n>\d{1,3})(?:\s*%|\s*percent)?$")
_VOLUME_STEP = re.compile(r"^(?:(?:turn|crank)\s+(?:the\s+)?volume\s+(?P<a>up|down)|turn\s+(?P<b>up|down)\s+the\s+volume"
                          r"|volume\s+(?P<c>up|down)|(?P<d>louder|quieter|softer))(?:\s+a\s+(?:bit|little))?$")
_MUTE = re.compile(r"^(?P<un>un)?mute(?:\s+(?:the\s+)?(?:sound|volume|audio|speakers?|laptop|computer))?$")
_MEDIA_NOUN = r"(?:the\s+)?(?:music|song|video|track|playback|media)"
_PAUSE = re.compile(rf"^pause(?:\s+{_MEDIA_NOUN}|\s+it)?$")
_RESUME = re.compile(rf"^(?:resume|unpause)(?:\s+{_MEDIA_NOUN}|\s+it)?$|^continue\s+{_MEDIA_NOUN}$")
_NEXT = re.compile(r"^(?:(?:play\s+)?(?:the\s+)?next\s+(?:song|track|video)|skip\s+(?:this\s+|the\s+)?(?:song|track|video))$")
_PREVIOUS = re.compile(r"^(?:(?:play\s+)?(?:the\s+)?previous\s+(?:song|track|video)|go\s+back\s+a\s+(?:song|track))$")
_TIME = re.compile(r"^(?:what(?:'s|\s+is)\s+the\s+time(?:\s+now)?|what\s+time\s+is\s+it(?:\s+now)?|tell\s+me\s+the\s+time)$")
_DATE = re.compile(r"^(?:what(?:'s|\s+is)\s+(?:the\s+date|today's\s+date)(?:\s+today)?|"
                   r"what\s+(?:day|date)\s+is\s+(?:it|today)(?:\s+today)?)$")

# Websites "open X" means (the AI would use open_url for these too).
SITES = {"youtube": "https://www.youtube.com", "gmail": "https://mail.google.com", "google": "https://www.google.com",
         "github": "https://github.com", "google drive": "https://drive.google.com", "drive": "https://drive.google.com",
         "google maps": "https://maps.google.com", "maps": "https://maps.google.com", "netflix": "https://www.netflix.com",
         "amazon": "https://www.amazon.in", "instagram": "https://www.instagram.com", "facebook": "https://www.facebook.com",
         "linkedin": "https://www.linkedin.com", "wikipedia": "https://www.wikipedia.org", "chatgpt": "https://chatgpt.com",
         "x": "https://x.com", "twitter": "https://x.com", "reddit": "https://www.reddit.com"}
_DISPLAY = {"vscode": "VS Code", "vs code": "VS Code", "whatsapp": "WhatsApp", "powershell": "PowerShell",
            "cmd": "Command Prompt", "youtube": "YouTube", "github": "GitHub", "linkedin": "LinkedIn",
            "chatgpt": "ChatGPT", "x": "X", "calc": "Calculator", "mspaint": "Paint", "msedge": "Edge"}


def _display(name: str) -> str:
    return _DISPLAY.get(name, name.title() if name.islower() else name)


def match(text: str) -> Shortcut | None:
    """The shortcut these words ask for, or None (then the AI handles them)."""
    if not ENABLED:
        return None
    t = _clean(text)
    if not t or len(t) > 60:
        return None
    if m := _VOLUME_SET.match(t):
        n = int(m["n"])
        return Shortcut("volume", n) if n <= 100 else None
    if m := _VOLUME_STEP.match(t):
        word = m["a"] or m["b"] or m["c"] or m["d"]
        return Shortcut("volume_step", "up" if word in ("up", "louder") else "down")
    if m := _MUTE.match(t):
        return Shortcut("mute", "off" if m["un"] else "on")
    for kind, rx in (("pause", _PAUSE), ("resume", _RESUME), ("next", _NEXT), ("previous", _PREVIOUS),
                     ("time", _TIME), ("date", _DATE)):
        if rx.match(t):
            return Shortcut(kind)
    if m := _PHONE_OPEN.match(t):  # "open WhatsApp on my phone" (before "open X", which would take it whole)
        return Shortcut("phone_open", m["name"].strip())
    if m := _OPEN.match(t):
        name = m["name"].strip()
        if name in tools._APP_ALIASES:
            return Shortcut("open", name)
        if name in SITES:
            return Shortcut("site", name)
        if name in start_apps():
            return Shortcut("open", name)
        return None
    if m := _CLOSE.match(t):
        name = m["name"].strip()
        if name in tools._APP_ALIASES or name in tools._PROCESS_ALIASES or name in start_apps():
            return Shortcut("close", name)
    return None


# ---------------------------------------------------------------------------------------------------- doing
def run(s: Shortcut) -> Result | None:
    """Do it. None: it couldn't be done here, so the AI should take the request instead."""
    sir = f", {settings.ADDRESS}" if settings.ADDRESS else ""
    try:
        if s.kind == "open":
            return _open(str(s.value), sir)
        if s.kind == "site":
            out = tools.open_url(SITES[str(s.value)])
            return Result(f"Opening {_display(str(s.value))}{sir}.", "open_url") if out.startswith("Opened") else None
        if s.kind == "close":
            return _close(str(s.value), sir)
        if s.kind == "phone_open":  # anything but "Opened X" (not found, locked, unreachable): the AI explains
            out = tools.FUNCTIONS["phone_open_app"](str(s.value))
            if out.startswith("Opened "):
                return Result(f"Opening {out[7:].removesuffix(' on the phone.')} on your phone{sir}.",
                              "phone_open_app")
            return None
        if s.kind == "volume":
            out = tools.set_volume(int(s.value))
            return Result(f"Volume at {int(s.value)} percent{sir}.", "set_volume") if out.startswith("Volume") else None
        if s.kind == "volume_step":
            return _volume_step(str(s.value), sir)
        if s.kind == "mute":
            return _mute(s.value == "on", sir)
        if s.kind in ("pause", "resume"):
            return _pause_resume(s.kind, sir)
        if s.kind in ("next", "previous"):
            tools.media_control(str(s.kind))
            return Result("Next track." if s.kind == "next" else "Previous track.", "media_control", speak=False)
        now = _dt.datetime.now()
        if s.kind == "time":
            return Result(f"It's {now.strftime('%I:%M %p').lstrip('0')}{sir}.")
        if s.kind == "date":
            return Result(f"It's {now.strftime('%A')}, {now.day} {now.strftime('%B %Y')}{sir}.")
    except Exception as e:  # never worse than before: the AI gets the request
        log.warning("shortcut %s failed (%s); asking the AI instead", s.kind, e)
    return None


def _open(name: str, sir: str) -> Result | None:
    if name in tools._APP_ALIASES:
        out = tools.open_app(name)
        return Result(f"Opening {_display(name)}{sir}.", "open_app") if out.startswith("Opened") else None
    app = start_apps().get(name)
    if not app:
        return None
    os.startfile("shell:AppsFolder\\" + app[1])  # the Start menu entry itself: no searching
    return Result(f"Opening {app[0]}{sir}.", "open_app")


def _close(name: str, sir: str) -> Result | None:
    shown = start_apps().get(name, (_display(name),))[0]
    out = tools.close_app(name)
    if out.startswith("Closed"):
        return Result(f"Closed {shown}{sir}.", "close_app")
    if out.startswith("No running process"):
        if name in tools._APP_ALIASES or name in tools._PROCESS_ALIASES:  # names whose process name is known
            return Result(f"{shown} isn't open{sir}.", "close_app")
        return None  # a Start menu app may run under another process name: the AI can look

    if out.startswith("The user declined"):
        return Result(f"Very well, I've left {shown} open.", "close_app")
    return None  # (a process name it won't close, say): the AI explains


def _volume_step(direction: str, sir: str) -> Result | None:
    v = tools._speakers()
    if v is None:
        tools.media_control("volume_up" if direction == "up" else "volume_down")
        return Result(f"Volume {direction}{sir}.", "media_control")
    now = round(v.GetMasterVolumeLevelScalar() * 100)
    new = max(0, min(100, now + (10 if direction == "up" else -10)))
    tools.set_volume(new)
    return Result(f"Volume {direction} to {new} percent{sir}.", "set_volume")


def _mute(on: bool, sir: str) -> Result | None:
    v = tools._speakers()
    if v is None:
        return None  # only a toggle key is left, which could do the opposite: the AI can check and say so
    v.SetMute(1 if on else 0, None)
    return Result("Muted." if on else f"Sound's back on{sir}.", "set_volume", speak=not on)


def _playing() -> bool | None:
    """Is another app playing sound right now? None if Windows won't say."""
    try:
        import comtypes
        comtypes.CoInitialize()
        from pycaw.pycaw import AudioUtilities
        return any(s.Process and s.Process.pid != os.getpid() and s.State == 1 for s in AudioUtilities.GetAllSessions())
    except Exception as e:
        log.debug("can't tell what's playing: %s", e)
        return None


def _pause_resume(kind: str, sir: str) -> Result | None:
    """The media key toggles, so only press it when it will do what was asked (otherwise "pause" would start the
    music again)."""
    playing = _playing()
    if playing is None:
        return None
    if kind == "pause" and not playing:
        return Result(f"Nothing is playing{sir}.")
    if kind == "resume" and playing:
        return Result(f"It's already playing{sir}.")
    tools.media_control("play_pause")
    return Result("Paused." if kind == "pause" else "Resumed.", "media_control", speak=False)


# ---------------------------------------------------------------------------------------------------- Start menu
_apps: dict[str, tuple[str, str]] = {}  # lower-case name -> (name, AppID)
_apps_loaded = 0.0
_apps_loading = threading.Lock()


def start_apps() -> dict[str, tuple[str, str]]:
    """The Start menu's apps (as Get-StartApps lists them), for "open Discord" without a search. Read in the
    background at start and refreshed hourly; empty until the first read finishes."""
    if time.time() - _apps_loaded > 3600:
        prepare()
    return _apps


def prepare():
    """Read the Start menu's apps in the background (any thread; returns at once)."""
    threading.Thread(target=_load_start_apps, name="start-apps", daemon=True).start()


def _load_start_apps():
    global _apps, _apps_loaded
    if not _apps_loading.acquire(blocking=False):
        return
    try:
        _apps_loaded = time.time()  # (also after a failure: don't retry on every command)
        ps = "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress"
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True,
                             text=True, encoding="utf-8", errors="replace", timeout=60,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        items = json.loads(out or "[]")
        items = [items] if isinstance(items, dict) else items
        apps = {}
        for a in items:
            name, appid = str(a.get("Name") or "").strip(), str(a.get("AppID") or "").strip()
            # "Uninstall X", "X Help" and the like are never what "open X" means
            if name and appid and not re.search(r"\b(uninstall|readme|help|license|documentation)\b", name, re.I):
                apps.setdefault(name.lower(), (name, appid))
        _apps = apps
        log.info("shortcuts: %d Start menu apps known", len(apps))
    except Exception as e:
        log.info("shortcuts: couldn't read the Start menu apps (%s)", e)
    finally:
        _apps_loading.release()
