"""The laptop's side of JARVIS Cloud (cloud/Code.gs, a free Google Apps Script in the owner's Google account).

While JARVIS runs it sends the script a heartbeat every minute, with the deadline list so reminders still arrive
when the laptop is off. If the heartbeats stop for 3 minutes, the script takes over the Telegram bot; when JARVIS
starts again it takes the bot back (deleteWebhook) and marks any reminders the cloud already sent. Quitting JARVIS
tells the script straight away, so it takes over at once.

Deploying (once): python cloud.py deploy  — uses Google's clasp tool (npx @google/clasp): sign in to Google in the
browser when asked, then open the link it prints once to authorise the script. Settings in data/cloud.json.
"""
from __future__ import annotations

import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

from settings import DATA, env, log, read_json, write_json

FILE = DATA / "cloud.json"
SRC = Path(__file__).parent / "cloud"
BUILD = DATA / "cloud_build"
BEAT_SECONDS = 60
_WINDOWS_TZ = {"India Standard Time": "Asia/Kolkata", "Sri Lanka Standard Time": "Asia/Colombo",
               "GMT Standard Time": "Europe/London", "Eastern Standard Time": "America/New_York",
               "Pacific Standard Time": "America/Los_Angeles", "Central Standard Time": "America/Chicago",
               "Arabian Standard Time": "Asia/Dubai", "Singapore Standard Time": "Asia/Singapore",
               "W. Europe Standard Time": "Europe/Berlin", "AUS Eastern Standard Time": "Australia/Sydney"}


def config() -> dict:
    return read_json(FILE, {})


def configured() -> bool:
    c = config()
    return bool(c.get("url") and c.get("key") and c.get("setup_done"))


def timezone() -> str:
    try:
        name = subprocess.run(["tzutil", "/g"], capture_output=True, text=True, timeout=5,
                              creationflags=0x08000000).stdout.strip()
        if name in _WINDOWS_TZ:
            return _WINDOWS_TZ[name]
    except Exception:
        pass
    off = -time.timezone // 3600
    return "Asia/Kolkata" if -time.timezone == 19800 else f"Etc/GMT{'-' if off >= 0 else '+'}{abs(off)}"


def _post(payload: dict, timeout: float = 30) -> dict:
    c = config()
    url = f"{c['url']}?key={urllib.parse.quote(c['key'])}"
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # follows Apps Script's redirect to the answer
        return json.loads(r.read() or b"{}")


def _deadlines() -> list:
    try:
        import deadlines
        items = read_json(deadlines.FILE, {"items": []}).get("items", [])
        return [{k: it.get(k) for k in ("id", "title", "due", "done", "reminded")} for it in items
                if not it.get("done")][-60:]
    except Exception:
        return []


def _city() -> str:
    try:
        import briefing
        return briefing._city()
    except Exception:
        return ""


def _apply_reminded(pairs: list):
    """Reminders the cloud sent while the laptop was off: don't send them again."""
    if not pairs:
        return
    try:
        import deadlines
        data = read_json(deadlines.FILE, {"items": []})
        for item_id, days in pairs:
            for it in data.get("items", []):
                if it.get("id") == item_id and days not in it.setdefault("reminded", []):
                    it["reminded"].append(days)
        write_json(deadlines.FILE, data)
    except Exception:
        log.exception("cloud: couldn't mark reminders")


class Cloud:
    def __init__(self):
        self._stop = threading.Event()
        self.last_ok = 0.0
        self.last_error = ""

    def start(self):
        if configured():
            threading.Thread(target=self._run, name="cloud", daemon=True).start()

    def stop(self, going_offline: bool = True):
        """Quitting JARVIS: tell the cloud now so it takes over Telegram at once."""
        self._stop.set()
        if going_offline and configured():
            try:
                _post({"type": "heartbeat", "offline": True, "laptop": socket.gethostname()}, timeout=8)
            except Exception:
                pass

    def beat(self) -> bool:
        try:
            out = _post({"type": "heartbeat", "laptop": socket.gethostname(), "deadlines": _deadlines(),
                         "city": _city()})
            _apply_reminded(out.get("reminded") or [])
            self.last_ok, self.last_error = time.time(), ""
            return True
        except Exception as e:
            self.last_error = type(e).__name__
            log.debug("cloud heartbeat failed: %s", e)
            return False

    def _run(self):
        self.beat()
        while not self._stop.wait(BEAT_SECONDS):
            self.beat()

    def status(self) -> str:
        if not configured():
            return ("JARVIS Cloud isn't set up yet. It's a free script in your Google account that answers your "
                    "Telegram chat while the laptop is off; set it up with: python cloud.py deploy")
        when = (f"last heartbeat {int(time.time() - self.last_ok)} s ago" if self.last_ok
                else f"no heartbeat yet{f' ({self.last_error})' if self.last_error else ''}")
        return f"JARVIS Cloud is set up ({when}). It takes over Telegram about 3 minutes after the laptop goes off."


CLOUD = Cloud()


# ---------- deploying (run by hand: python cloud.py deploy) ----------
def _clasp(*args: str, cwd: Path, capture: bool = True) -> subprocess.CompletedProcess:
    npx = shutil.which("npx") or shutil.which("npx.cmd")
    if not npx:
        raise SystemExit("Node.js isn't installed (npx not found).")
    return subprocess.run([npx, "-y", "@google/clasp@3", *args], cwd=cwd, text=True,
                          capture_output=capture, timeout=600)


def setup_remote() -> str:
    """Send the script what it needs (bot token, owner chat, Gemini key...). Secrets go only to the owner's script."""
    import settings
    import telegram_bot
    owner = read_json(telegram_bot.STATE_FILE, {}).get("owner")
    gemini = env("GEMINI_API_KEY") or (env("JARVIS_API_KEY") if "generativelanguage" in env(
        "JARVIS_BASE_URL", "generativelanguage") else "")
    import briefing
    payload = {"type": "setup", "bot_token": telegram_bot.TOKEN, "owner_chat": owner, "gemini_key": gemini,
               "city": briefing._city(), "address": settings.ADDRESS, "tz": timezone(),
               "name": socket.gethostname(), "web_url": config().get("url")}
    if not payload["bot_token"] or not owner:
        return "Telegram isn't paired yet, so the cloud would have nobody to answer."
    out = _post(payload, timeout=60)
    if out.get("ok"):
        c = config()
        c["setup_done"] = True
        write_json(FILE, c)
        return "JARVIS Cloud is set up."
    return f"Setup failed: {out}"


def deploy():
    c = config()
    c.setdefault("key", secrets.token_urlsafe(24))
    write_json(FILE, c)
    BUILD.mkdir(parents=True, exist_ok=True)
    code = (SRC / "Code.gs").read_text(encoding="utf-8").replace("__JARVIS_CLOUD_KEY__", c["key"])
    (BUILD / "Code.gs").write_text(code, encoding="utf-8")
    manifest = json.loads((SRC / "appsscript.json").read_text(encoding="utf-8"))
    manifest["timeZone"] = timezone()
    (BUILD / "appsscript.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    home_rc = Path(os.environ.get("USERPROFILE", str(Path.home()))) / ".clasprc.json"
    if not home_rc.exists():
        print("Sign in to Google in the browser window that opens (this lets clasp upload the script)...")
        r = _clasp("login", cwd=BUILD, capture=False)
        if r.returncode:
            raise SystemExit("clasp login didn't finish.")
    if not (BUILD / ".clasp.json").exists():
        r = _clasp("create-script", "--type", "webapp", "--title", "JARVIS Cloud", "--rootDir", ".", cwd=BUILD)
        print(r.stdout[-800:], r.stderr[-800:])
        if r.returncode:
            if "Apps Script API" in (r.stdout + r.stderr):
                raise SystemExit("Turn on 'Google Apps Script API' at https://script.google.com/home/usersettings "
                                 "and run this again.")
            raise SystemExit("Couldn't create the script.")
        # clasp writes the manifest from the server: put ours back
        (BUILD / "appsscript.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    r = _clasp("push", "--force", cwd=BUILD)
    print(r.stdout[-800:], r.stderr[-800:])
    if r.returncode:
        raise SystemExit("Upload failed.")
    args = ["create-deployment", "--description", "JARVIS Cloud"]
    if c.get("deployment"):
        args += ["--deploymentId", c["deployment"]]
    r = _clasp(*args, cwd=BUILD)
    print(r.stdout[-800:], r.stderr[-800:])
    import re
    m = re.search(r"(AKfy[\w-]{20,})", r.stdout + r.stderr)
    if not m:
        raise SystemExit("Deployment failed.")
    url = f"https://script.google.com/macros/s/{m.group(1)}/exec"
    if c.get("setup_done") and c.get("url") == url:  # an update to the running script: nothing else to do
        print("\nUpdated JARVIS Cloud at the same address; it keeps running.")
        return
    c["deployment"], c["url"], c["setup_done"] = m.group(1), url, False
    write_json(FILE, c)
    print("\nDeployed. Now open this link once in your browser and allow access (it's your own script):")
    print("  " + c["url"])
    print("Then run:  python cloud.py setup")


if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).parent / ".env")
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "deploy":
        deploy()
    elif cmd == "setup":
        print(setup_remote())
    elif cmd == "beat":
        print("heartbeat ok" if CLOUD.beat() else f"heartbeat failed: {CLOUD.last_error}")
    else:
        print(CLOUD.status())
