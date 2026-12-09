"""Shared paths, persistent UI settings and logging for JARVIS."""
from __future__ import annotations

import json
import logging
import logging.handlers
import os
import sys
import tempfile
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
DATA.mkdir(exist_ok=True)

SETTINGS_FILE = DATA / "settings.json"
DEFAULTS = {
    "wake_word": True,          # always listening for "Hey Jarvis"
    "speak": True,              # read replies aloud
    "start_with_windows": True, # launch hidden in the tray at login
    "follow_up": True,          # conversation mode: after a spoken reply, listen for the next command (no wake word)
    "orb_pinned": False,        # keep the small floating orb on the desktop, over other windows
    "orb_pos": None,            # where the user dropped the floating orb: [x, y] on the screen
}

_lock = threading.Lock()


def load() -> dict:
    data = dict(DEFAULTS)
    try:
        data.update(json.loads(SETTINGS_FILE.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    return data


def save(values: dict) -> None:
    with _lock:
        SETTINGS_FILE.write_text(json.dumps(values, indent=2), encoding="utf-8")


def first_run() -> bool:
    return not SETTINGS_FILE.exists()


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, "").strip() or default


# How JARVIS addresses the user ("sir", "ma'am", "boss", a name...). JARVIS_ADDRESS=none turns it off.
ADDRESS = "" if env("JARVIS_ADDRESS", "sir").lower() == "none" else env("JARVIS_ADDRESS", "sir")


def setup_logging() -> logging.Logger:
    log = logging.getLogger("jarvis")
    if not log.handlers:
        # JARVIS_LOG_FILE: somewhere else to log (test runs use it to keep JARVIS's own log clean). The test suite
        # (python -m unittest) never writes to JARVIS's own log, even from a test file that doesn't set it.
        test_run = sys.argv[0].endswith("-m unittest")
        path = (os.environ.get("JARVIS_LOG_FILE", "").strip()
                or (Path(tempfile.gettempdir()) / "jarvis_test.log" if test_run else DATA / "jarvis.log"))
        handler = logging.handlers.RotatingFileHandler(path, maxBytes=1_000_000, backupCount=2, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(threadName)s: %(message)s"))
        log.addHandler(handler)
        log.setLevel(logging.INFO)
    return log


log = setup_logging()


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def documents_dir() -> Path:
    """The real Documents folder (often under OneDrive)."""
    import ctypes
    buf = ctypes.create_unicode_buffer(260)
    try:
        if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0 and buf.value:  # CSIDL_PERSONAL
            return Path(buf.value)
    except Exception:
        pass
    return Path.home() / "Documents"


def notes_dir() -> Path:
    """Where JARVIS saves notes it writes for the user (lecture notes, flashcards...)."""
    d = Path(env("JARVIS_NOTES_DIR") or documents_dir() / "JARVIS Notes")
    d.mkdir(parents=True, exist_ok=True)
    return d


def write_json(path: Path, value) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
