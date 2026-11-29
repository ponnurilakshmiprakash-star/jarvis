"""Laptop-control tools for JARVIS.

Each tool is a plain Python function plus a JSON schema in TOOLS. Side-effecting tools go through
safety.allow(), which implements the permission mode chosen in .env (see safety.py).
"""
from __future__ import annotations

import base64
import ctypes
import datetime as _dt
import fnmatch
import html as _html
import inspect
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path

# Make screenshots and mouse coordinates use the same (physical) pixels.
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    pass

import psutil
import pyautogui
import pyperclip
from PIL import ImageGrab

import safety
from settings import DATA, env, log

pyautogui.FAILSAFE = True  # slam the mouse into a screen corner to abort automation
pyautogui.PAUSE = 0.05
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Set by the app at startup (memory.Memory and routines.Routines instances).
MEMORY = None
ROUTINES = None
VOICE_ID = None  # voiceid.VoiceID, set by the app
TELEGRAM = None  # telegram_bot.TelegramBot, set by the app
SPEAKER = None   # voice.Speaker, set by the app (voice previews, the alarm)
PROACTIVE = None  # briefing.Proactive, set by the app
INTRUDER = None  # security.IntruderAlert, set by the app
FOCUS = None     # focus.FocusMode, set by the app
WATCHERS = None  # watchers.Watchers, set by the app
PRESENCE = None  # presence.Presence, set by the app
NOTIFY = None  # tell the user something later (e.g. Google sign-in finished), set by the app
RECORDER = None  # recorder.Recorder, set by the app
GESTURES = None  # gestures.Gestures, set by the app
WELLBEING = None  # wellbeing.Wellbeing, set by the app
DESK = None      # holodesk.HoloDesk, set by the app
VERSION = 0     # bumped when learnt skills are added or removed (the brain refreshes its tool list)

LANGUAGE = env("JARVIS_LANGUAGE", "en-IN")
REGION = (LANGUAGE.split("-")[1] if "-" in LANGUAGE else "US").upper()
# Web search filtering for the owner: off | moderate | strict. A voice that isn't the owner's always gets strict.
SAFE_SEARCH = env("JARVIS_SAFE_SEARCH", "moderate").strip().lower()
FAMILY_SAFE = False  # set by the brain while someone other than the owner is talking
_KP = {"off": "-2", "moderate": "-1", "strict": "1"}
_ADULT = re.compile(r"porn|xxx|\bsex|nsfw|hentai|fap|nude|naked|onlyfans|only ?leaks?|xvideos|xhamster|xnxx|"
                    r"redtube|youporn|brazzers|chaturbate|stripchat|camgirl|\bcams?\b|escort|erotic|milf|leak(?:ed|s)?\b|"
                    r"18\+|adult", re.I)


def _kp() -> str:
    """DuckDuckGo's safe-search parameter for this request."""
    return "1" if FAMILY_SAFE else _KP.get(SAFE_SEARCH, "-1")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0.0.0 Safari/537.36")
_screen_scale = 1.0  # screenshot-pixels -> real-pixels factor from the last screenshot


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _known_folders() -> dict[str, str]:
    """Real locations of Desktop/Documents/etc. (they often live under OneDrive)."""
    ps = ("'Desktop','MyDocuments','MyPictures','MyMusic','MyVideos' | "
          "ForEach-Object { $_ + '=' + [Environment]::GetFolderPath($_) }")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                             timeout=15, creationflags=NO_WINDOW).stdout
    except Exception:
        return {"downloads": str(Path.home() / "Downloads")}
    names = {"Desktop": "desktop", "MyDocuments": "documents", "MyPictures": "pictures",
             "MyMusic": "music", "MyVideos": "videos"}
    folders = {}
    for line in out.splitlines():
        k, _, v = line.partition("=")
        if k in names and v:
            folders[names[k]] = v.strip()
    folders["downloads"] = str(Path.home() / "Downloads")
    return folders


KNOWN_FOLDERS = _known_folders()


def _resolve(path: str) -> Path:
    path = os.path.expandvars((path or "~").strip().strip('"'))
    parts = Path(path).parts
    if parts and parts[0] == "~" and len(parts) > 1 and parts[1].lower() in KNOWN_FOLDERS:
        return Path(KNOWN_FOLDERS[parts[1].lower()], *parts[2:])
    if parts and parts[0].lower() in KNOWN_FOLDERS and not Path(path).exists():
        return Path(KNOWN_FOLDERS[parts[0].lower()], *parts[1:])
    return Path(os.path.expanduser(path))


def _truncate(text: str, limit: int = 12000) -> str:
    return text if len(text) <= limit else text[:limit] + f"\n...[truncated {len(text) - limit} chars]"


def _http(url: str, data: dict | None = None, timeout: float = 15, accept: str = "*/*") -> str:
    """GET (or POST with `data`) a page as text. A GET that hits a passing server error (a 503 from the weather
    service, say) or a dropped connection is tried once more at once: cheaper than the AI giving up on the tool and
    searching the web instead. A timeout isn't retried (that would only double the wait)."""
    body = urllib.parse.urlencode(data).encode() if data else None
    req = urllib.request.Request(url, data=body, headers={
        "User-Agent": UA, "Accept": accept, "Accept-Language": f"{LANGUAGE},en;q=0.8"})
    tries = 1 if body else 2
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read(4_000_000)
                charset = r.headers.get_content_charset() or "utf-8"
            return raw.decode(charset, errors="replace")
        except urllib.error.HTTPError as e:
            if e.code < 500 or attempt == tries - 1:
                raise
        except (urllib.error.URLError, ConnectionError) as e:
            if isinstance(getattr(e, "reason", None), TimeoutError) or attempt == tries - 1:
                raise
        time.sleep(0.4)
    raise RuntimeError("unreachable")


def _strip_tags(s: str) -> str:
    return _html.unescape(re.sub(r"<[^>]+>", "", s or "")).strip()


# ---------------------------------------------------------------------------
# System & apps
# ---------------------------------------------------------------------------
def run_powershell(command: str, timeout_seconds: int = 90) -> str:
    if not safety.allow(f"run this PowerShell command:\n\n{command}", safety.powershell_danger(command)):
        return "The user declined this command (or didn't answer). Don't retry it."
    timeout_seconds = max(5, min(int(timeout_seconds or 90), 900))
    wrapped = "[Console]::OutputEncoding = [Text.Encoding]::UTF8; $ProgressPreference = 'SilentlyContinue'; " + command
    try:
        proc = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", wrapped],
                              capture_output=True, timeout=timeout_seconds, creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        return f"Command timed out after {timeout_seconds}s."
    out = proc.stdout.decode("utf-8", errors="replace")
    err = proc.stderr.decode("utf-8", errors="replace")
    text = out + (("\n[stderr]\n" + err) if err.strip() else "")
    return _truncate(f"exit code {proc.returncode}\n{text.strip() or '(no output)'}")


_APP_ALIASES = {
    "notepad": "notepad", "calculator": "calc", "calc": "calc", "paint": "mspaint",
    "file explorer": "explorer", "explorer": "explorer", "files": "explorer", "settings": "ms-settings:",
    "task manager": "taskmgr", "cmd": "cmd", "command prompt": "cmd", "terminal": "wt",
    "powershell": "powershell", "chrome": "chrome", "google chrome": "chrome", "edge": "msedge",
    "microsoft edge": "msedge", "word": "winword", "excel": "excel", "powerpoint": "powerpnt",
    "vscode": "code", "vs code": "code", "visual studio code": "code", "spotify": "spotify:",
    "camera": "microsoft.windows.camera:", "store": "ms-windows-store:", "microsoft store": "ms-windows-store:",
    "mail": "outlookmail:", "calendar": "outlookcal:", "photos": "ms-photos:", "clock": "ms-clock:",
    "snipping tool": "ms-screenclip:", "whatsapp": "whatsapp:", "brave": "brave", "brave browser": "brave",
    "firefox": "firefox", "mozilla firefox": "firefox",
}
_PROCESS_ALIASES = {"edge": "msedge", "microsoft edge": "msedge", "google chrome": "chrome", "word": "winword",
                    "powerpoint": "powerpnt", "vs code": "code", "vscode": "code", "visual studio code": "code",
                    "calculator": "calculatorapp", "task manager": "taskmgr", "paint": "mspaint",
                    "whatsapp": "whatsapp", "teams": "ms-teams"}


def open_app(name: str) -> str:
    global _last_browser
    target = _APP_ALIASES.get(name.strip().lower(), name)
    exe = _browser_exe(name)
    if exe:  # websites asked for next should open in this browser, even before its window appears
        _last_browser = (exe, time.time())
    try:
        os.startfile(target)
        return f"Opened {name}."
    except OSError:
        pass
    safe = name.replace("'", "").replace("[", "").replace("]", "")
    ps = (f"$a = Get-StartApps | Where-Object {{ $_.Name -like '*{safe}*' }} | Select-Object -First 1; "
          "if ($a) { Start-Process ('shell:AppsFolder\\' + $a.AppID); $a.Name } else { 'NOTFOUND' }")
    proc = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                          creationflags=NO_WINDOW, timeout=30)
    result = proc.stdout.strip()
    if result and result != "NOTFOUND":
        return f"Opened {result}."
    return f"Could not find an app called '{name}'. It may not be installed (winget can install it)."


def close_app(process_name: str) -> str:
    name = process_name.strip().lower().removesuffix(".exe")
    name = _PROCESS_ALIASES.get(name, name)
    procs = [p for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower().removesuffix(".exe") == name]
    if not procs:
        procs = [p for p in psutil.process_iter(["name"]) if name in (p.info["name"] or "").lower()]
    if not procs:
        return f"No running process named {process_name}."
    if name in ("explorer", "csrss", "winlogon", "svchost", "lsass", "dwm", "python", "pythonw"):
        return f"Refusing to kill {name}: it's part of Windows or JARVIS itself."
    if not safety.allow(f"close {len(procs)} process(es) named '{procs[0].info['name']}'"):
        return "The user declined."
    for p in procs:
        try:
            p.terminate()
        except psutil.Error:
            pass
    return f"Closed {len(procs)} process(es) named {procs[0].info['name']}."


def system_info() -> str:
    battery = psutil.sensors_battery()
    disk = shutil.disk_usage(Path.home().anchor)
    vm = psutil.virtual_memory()
    up = _dt.timedelta(seconds=int(time.time() - psutil.boot_time()))
    lines = [
        f"OS: {platform.platform()}",
        f"Time: {_dt.datetime.now():%A %d %B %Y, %I:%M %p}",
        f"Uptime: {up}",
        f"CPU usage: {psutil.cpu_percent(interval=0.5)}% over {psutil.cpu_count()} logical cores",
        f"RAM: {vm.used / 2**30:.1f} / {vm.total / 2**30:.1f} GB used ({vm.percent}%)",
        f"System disk: {disk.free / 2**30:.0f} GB free of {disk.total / 2**30:.0f} GB",
    ]
    if battery:
        left = ""
        if not battery.power_plugged and battery.secsleft not in (psutil.POWER_TIME_UNKNOWN, psutil.POWER_TIME_UNLIMITED):
            left = f", about {battery.secsleft // 60} min left"
        lines.append(f"Battery: {battery.percent:.0f}% ({'charging' if battery.power_plugged else 'on battery'}{left})")
    volume = volume_text()
    if volume:
        lines.append(f"Volume: {volume}")
    try:
        wifi = subprocess.run(["netsh", "wlan", "show", "interfaces"], capture_output=True, text=True, timeout=5,
                              creationflags=NO_WINDOW).stdout
        ssid = re.search(r"^\s*SSID\s*:\s*(.+)$", wifi, re.M)
        signal = re.search(r"^\s*Signal\s*:\s*(\S+)", wifi, re.M)
        if ssid:
            lines.append(f"Wi-Fi: {ssid.group(1).strip()} ({signal.group(1) if signal else '?'} signal)")
    except Exception:
        pass
    top = sorted(psutil.process_iter(["name", "memory_info"]),
                 key=lambda p: p.info["memory_info"].rss if p.info["memory_info"] else 0, reverse=True)[:5]
    lines.append("Top memory processes: " + ", ".join(
        f"{p.info['name']} ({p.info['memory_info'].rss / 2**20:.0f} MB)" for p in top if p.info["memory_info"]))
    return "\n".join(lines)


def power_action(action: str) -> str:
    cmds = {
        "lock": lambda: ctypes.windll.user32.LockWorkStation(),
        "sleep": lambda: subprocess.run(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"]),
        "shutdown": lambda: subprocess.run(["shutdown", "/s", "/t", "30"], creationflags=NO_WINDOW),
        "restart": lambda: subprocess.run(["shutdown", "/r", "/t", "30"], creationflags=NO_WINDOW),
        "sign_out": lambda: subprocess.run(["shutdown", "/l"], creationflags=NO_WINDOW),
        "cancel_shutdown": lambda: subprocess.run(["shutdown", "/a"], creationflags=NO_WINDOW),
    }
    if action not in cmds:
        return f"Unknown power action {action}."
    if action not in ("cancel_shutdown", "lock") and not safety.allow(f"{action.replace('_', ' ')} the computer"):
        return "The user declined."
    cmds[action]()
    return f"Power action '{action}' started." + (
        " It happens in 30 seconds; say 'cancel shutdown' to abort." if action in ("shutdown", "restart") else "")


# ---------------------------------------------------------------------------
# Web
# ---------------------------------------------------------------------------
# Browsers JARVIS knows, by the names people say -> their program file.
_BROWSERS = {"brave": "brave.exe", "chrome": "chrome.exe", "google chrome": "chrome.exe", "edge": "msedge.exe",
             "microsoft edge": "msedge.exe", "firefox": "firefox.exe", "mozilla firefox": "firefox.exe",
             "opera": "opera.exe", "opera gx": "opera.exe", "vivaldi": "vivaldi.exe", "chromium": "chromium.exe"}
_BROWSER_NAMES = {"brave.exe": "Brave", "chrome.exe": "Chrome", "msedge.exe": "Edge", "firefox.exe": "Firefox",
                  "opera.exe": "Opera", "vivaldi.exe": "Vivaldi", "chromium.exe": "Chromium"}
PREFERRED_BROWSER = env("JARVIS_BROWSER")  # used when no browser window is open (instead of Windows' default)
_JUST_OPENED = 20  # seconds: a browser open_app just started wins even before its window appears
_last_browser = ("", 0.0)  # (program file, when) of the browser open_app last started


def _browser_exe(name: str) -> str | None:
    name = (name or "").strip().lower().removesuffix(".exe").removesuffix(" browser").strip()
    return _BROWSERS.get(name) or (name + ".exe" if name + ".exe" in _BROWSER_NAMES else None)


def _browser_in_use() -> str | None:
    """Program path of the browser the user used most recently: the top-most browser window on this desktop."""
    import win32gui
    import win32process
    found: list[str] = []

    def visit(hwnd, _):
        if found or not win32gui.IsWindowVisible(hwnd) or not win32gui.GetWindowText(hwnd).strip():
            return True
        if win32gui.GetWindow(hwnd, 4):  # GW_OWNER: a dialog or popup, not a browser window
            return True
        cloaked = ctypes.c_int(0)  # windows on another virtual desktop (or hidden by Windows) are "cloaked"
        ctypes.windll.dwmapi.DwmGetWindowAttribute(ctypes.c_void_p(hwnd), 14, ctypes.byref(cloaked), 4)
        if cloaked.value:
            return True
        try:
            p = psutil.Process(win32process.GetWindowThreadProcessId(hwnd)[1])
            if p.name().lower() in _BROWSER_NAMES:
                found.append(p.exe())
        except (psutil.Error, OSError):
            pass
        return True

    try:
        win32gui.EnumWindows(visit, None)  # top-most window first
    except Exception as e:
        log.info("couldn't check which browser is in use: %s", e)
    return found[0] if found else None


def _browse(url: str, browser: str = "") -> str:
    """Open url in: the browser named, else one JARVIS just opened, else the one the user is using,
    else JARVIS_BROWSER, else Windows' default. Returns the browser's name for the reply."""
    url = url.replace('"', "%22")
    candidates = []
    if browser:
        candidates.append(_browser_exe(browser) or browser)
    if _last_browser[0] and time.time() - _last_browser[1] < _JUST_OPENED:
        candidates.append(_last_browser[0])
    candidates.append(_browser_in_use())
    if PREFERRED_BROWSER:
        candidates.append(_browser_exe(PREFERRED_BROWSER) or PREFERRED_BROWSER)
    for program in filter(None, candidates):
        try:
            os.startfile(program, arguments=f'"{url}"')  # a running browser opens it as a new tab
        except OSError as e:
            log.info("couldn't open %s with %s: %s", url, program, e)
            continue
        exe = Path(program).name.lower()
        return _BROWSER_NAMES.get(exe, Path(program).stem.title())
    webbrowser.open(url)
    return "the default browser"


def open_url(url: str, browser: str = "") -> str:
    url = url.strip()
    if re.match(r"^[a-z][a-z0-9+.-]*:(?!//)", url, re.I) and not url.lower().startswith(("http:", "https:")):
        os.startfile(url)  # ms-settings:, mailto:, spotify:, ...
        return f"Opened {url}."
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    used = _browse(url, browser)
    wanted = _BROWSER_NAMES.get(_browser_exe(browser) or "", "")
    return f"Opened {url} in {used}" + (f" ({wanted} couldn't be opened)." if wanted and used != wanted else ".")


def search_web_in_browser(query: str, browser: str = "") -> str:
    used = _browse("https://www.google.com/search?q=" + urllib.parse.quote_plus(query), browser)
    return f"Opened a Google search for '{query}' in {used}."


def web_search(query: str, max_results: int = 6) -> str:
    """Search DuckDuckGo and return titles, links and snippets for JARVIS to read."""
    max_results = max(1, min(int(max_results or 6), 10))
    kl = f"{REGION.lower()}-{LANGUAGE.split('-')[0]}"
    results = []
    page = ""
    try:
        page = _http("https://html.duckduckgo.com/html/", data={"q": query, "kl": kl, "kp": _kp()})
        links = re.findall(r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>', page, re.S)
        snippets = re.findall(r'class="result__snippet"[^>]*>(.*?)</(?:a|div|td)>', page, re.S)
        for i, (href, title) in enumerate(links):
            if "uddg=" in href:
                href = urllib.parse.unquote(urllib.parse.parse_qs(urllib.parse.urlparse(href).query)["uddg"][0])
            if "duckduckgo.com/y.js" in href or "ad_domain" in href:
                continue
            results.append((_strip_tags(title), href, _strip_tags(snippets[i]) if i < len(snippets) else ""))
    except Exception as e:
        log.warning("duckduckgo html failed: %s", e)
    if not results:
        try:
            page = _http("https://lite.duckduckgo.com/lite/", data={"q": query, "kl": kl, "kp": _kp()})
            links = re.findall(r"<a[^>]+href=\"([^\"]+)\"[^>]+class=['\"]result-link['\"][^>]*>(.*?)</a>", page, re.S)
            snippets = re.findall(r"class=['\"]result-snippet['\"][^>]*>(.*?)</td>", page, re.S)
            for i, (href, title) in enumerate(links):
                if "uddg=" in href:
                    href = urllib.parse.unquote(urllib.parse.parse_qs(urllib.parse.urlparse(href).query)["uddg"][0])
                results.append((_strip_tags(title), href, _strip_tags(snippets[i]) if i < len(snippets) else ""))
        except Exception as e:
            return f"Web search failed ({type(e).__name__}: {e}). Try read_webpage on a likely site, or get_news."
    if FAMILY_SAFE or SAFE_SEARCH == "strict":  # DuckDuckGo's HTML page ignores its own safe-search setting
        kept = [r for r in results if not _ADULT.search(f"{r[0]} {urllib.parse.urlparse(r[1]).netloc}")]
        if results and not kept:
            return "No suitable results (safe search is on for this request)."
        results = kept
    if not results:
        if "anomaly" in page.lower():
            log.warning("duckduckgo is showing a bot check (too many searches)")
            return ("The search engine is rate-limiting me for a few minutes (too many searches). Use "
                    "search_web_in_browser to show results in the browser, or read_webpage on a likely site.")
        return "No results. Try different words."
    lines = [f"{n}. {t}\n   {u}\n   {s}" for n, (t, u, s) in enumerate(results[:max_results], 1)]
    return f"Search results for '{query}':\n" + "\n".join(lines) + \
        "\n(Use read_webpage on a result for full details if the snippets aren't enough.)"


class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "nav", "footer", "header", "form", "iframe", "button", "aside"}
    BLOCK = {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section", "article", "table"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        elif tag == "title":
            self._in_title = False
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self.skip:
            self.parts.append(data)


def read_webpage(url: str, max_chars: int = 8000) -> str:
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    try:
        page = _http(url, accept="text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.5")
    except Exception as e:
        return f"Couldn't load {url}: {type(e).__name__}: {e}"
    parser = _TextExtractor()
    try:
        parser.feed(page)
    except Exception:
        pass
    text = "".join(parser.parts)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text).strip()
    max_chars = max(1000, min(int(max_chars or 8000), 30000))
    return _truncate(f"Title: {parser.title.strip()}\nURL: {url}\n\n{text}", max_chars)


_WMO = {0: "clear sky", 1: "mainly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "freezing fog",
        51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 56: "freezing drizzle", 57: "freezing drizzle",
        61: "light rain", 63: "rain", 65: "heavy rain", 66: "freezing rain", 67: "freezing rain",
        71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains", 80: "light showers", 81: "showers",
        82: "violent showers", 85: "snow showers", 86: "heavy snow showers", 95: "thunderstorm",
        96: "thunderstorm with hail", 99: "severe thunderstorm with hail"}


_HERE = re.compile(r"^\s*(?:here|my (?:current )?(?:location|city|area|place)|current (?:location|city)|"
                   r"(?:my|this) (?:town|place)|local|near me|where i am|)\s*$", re.I)


def get_weather(location: str = "") -> str:
    """Current weather and 3-day forecast from Open-Meteo (free, no key)."""
    if _HERE.match(location or ""):
        import briefing
        location = briefing._city()
        if not location:
            return ("I don't know which city the user is in yet. Ask them, and offer to remember it "
                    "(e.g. they can say 'remember I live in Chennai').")
    q = urllib.parse.quote(location.split(",")[0].strip())
    try:
        geo = json.loads(_http(f"https://geocoding-api.open-meteo.com/v1/search?name={q}&count=5&language=en"))
    except Exception as e:
        return f"Weather lookup failed: {e}"
    places = geo.get("results") or []
    if not places:
        return f"I couldn't find a place called '{location}'."
    hint = location.lower()
    place = next((p for p in places if p.get("country", "").lower() in hint or p.get("admin1", "").lower() in hint),
                 places[0])
    params = urllib.parse.urlencode({
        "latitude": place["latitude"], "longitude": place["longitude"], "timezone": "auto", "forecast_days": 3,
        "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m,precipitation",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,sunrise,sunset,uv_index_max",
    })
    try:
        w = json.loads(_http(f"https://api.open-meteo.com/v1/forecast?{params}"))
    except Exception as e:
        return f"Weather lookup failed: {e}"
    c, d = w["current"], w["daily"]
    name = ", ".join(x for x in (place.get("name"), place.get("admin1"), place.get("country")) if x)
    lines = [f"Weather for {name} (local time {c['time'].replace('T', ' ')}):",
             f"Now: {_WMO.get(c['weather_code'], 'unknown')}, {c['temperature_2m']}°C (feels {c['apparent_temperature']}°C), "
             f"humidity {c['relative_humidity_2m']}%, wind {c['wind_speed_10m']} km/h, precipitation {c['precipitation']} mm"]
    for i, day in enumerate(d["time"]):
        label = ["Today", "Tomorrow"][i] if i < 2 else _dt.date.fromisoformat(day).strftime("%A")
        lines.append(f"{label}: {_WMO.get(d['weather_code'][i], '?')}, {d['temperature_2m_min'][i]}–{d['temperature_2m_max'][i]}°C, "
                     f"rain chance {d['precipitation_probability_max'][i]}%, UV {d['uv_index_max'][i]}, "
                     f"sunrise {d['sunrise'][i][-5:]}, sunset {d['sunset'][i][-5:]}")
    return "\n".join(lines)


def get_news(topic: str = "", max_items: int = 8) -> str:
    """Latest headlines from Google News (optionally about a topic)."""
    lang = LANGUAGE.split("-")[0]
    loc = f"hl={LANGUAGE}&gl={REGION}&ceid={REGION}:{lang}"
    url = (f"https://news.google.com/rss/search?q={urllib.parse.quote(topic)}&{loc}" if topic.strip()
           else f"https://news.google.com/rss?{loc}")
    try:
        root = ET.fromstring(_http(url, accept="application/rss+xml,application/xml"))
    except Exception as e:
        return f"News lookup failed: {e}"
    items = root.findall("./channel/item")[: max(1, min(int(max_items or 8), 20))]
    if not items:
        return f"No news found{' about ' + topic if topic else ''}."
    now = _dt.datetime.now(_dt.timezone.utc)
    lines = []
    for it in items:
        title = it.findtext("title") or ""
        source = it.findtext("source") or ""
        if source and title.endswith(" - " + source):
            title = title[: -len(source) - 3]
        age = ""
        try:
            from email.utils import parsedate_to_datetime
            hours = (now - parsedate_to_datetime(it.findtext("pubDate"))).total_seconds() / 3600
            age = f"{int(hours * 60)} min ago" if hours < 1 else f"{int(hours)} h ago" if hours < 48 else f"{int(hours / 24)} days ago"
        except Exception:
            pass
        lines.append(f"- {title} ({source}{', ' + age if age else ''})")
    return f"Headlines{' about ' + topic if topic else ''}:\n" + "\n".join(lines)


def play_youtube(query: str, browser: str = "") -> str:
    """Find the top YouTube result and start playing it."""
    try:
        page = _http("https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(query))
        ids = re.findall(r'"videoId":"([\w-]{11})"', page)
        if ids:
            used = _browse(f"https://www.youtube.com/watch?v={ids[0]}", browser)
            return f"Playing the top YouTube result for '{query}' in {used}."
    except Exception as e:
        log.warning("youtube lookup failed: %s", e)
    used = _browse("https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(query), browser)
    return f"Opened YouTube results for '{query}' in {used}. Use a screenshot + click to pick a video."


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------
def list_files(path: str = "~", pattern: str = "*") -> str:
    p = _resolve(path)
    if not p.exists():
        return f"Path not found: {p}"
    items = sorted(p.glob(pattern or "*"), key=lambda i: (not i.is_dir(), i.name.lower()))[:300]
    rows = []
    for i in items:
        try:
            st = i.stat()
            mod = _dt.datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M")
            rows.append(f"[DIR]  {i.name}" if i.is_dir() else f"       {i.name}  ({st.st_size:,} bytes, modified {mod})")
        except OSError:
            rows.append(f"       {i.name}")
    return f"{p} — {len(rows)} item(s)\n" + "\n".join(rows)


_SKIP_DIRS = {"appdata", "node_modules", ".git", "$recycle.bin", "windows", "program files", "program files (x86)",
              "programdata", ".venv", "venv", "__pycache__", "site-packages", ".cache", "system volume information"}


def find_files(name: str, folder: str = "~", max_results: int = 40) -> str:
    """Recursively find files/folders whose name matches (substring or wildcard like '*.pdf')."""
    root = _resolve(folder)
    if not root.exists():
        return f"Folder not found: {root}"
    pat = name.lower().strip()
    wildcard = any(ch in pat for ch in "*?[")
    found, deadline = [], time.time() + 20
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d.lower() not in _SKIP_DIRS and not d.startswith(".")]
        for entry in dirnames + filenames:
            low = entry.lower()
            if (fnmatch.fnmatch(low, pat) if wildcard else pat in low):
                full = Path(dirpath, entry)
                try:
                    mod = _dt.datetime.fromtimestamp(full.stat().st_mtime).strftime("%Y-%m-%d")
                except OSError:
                    mod = "?"
                found.append(f"{full}  (modified {mod})")
                if len(found) >= max_results:
                    return "\n".join(found) + "\n(more results exist; narrow the search)"
        if time.time() > deadline:
            found.append("(stopped searching after 20 s; try a more specific folder)")
            break
    return "\n".join(found) if found else f"Nothing named like '{name}' under {root}."


def _document_text(p: Path) -> str:
    """Text of a PDF, Word or PowerPoint file (for summaries, notes and quizzes)."""
    suffix = p.suffix.lower()
    if suffix == ".pdf":
        from pypdf import PdfReader
        reader = PdfReader(str(p))
        pages = [f"[page {i + 1}]\n{(page.extract_text() or '').strip()}" for i, page in enumerate(reader.pages[:200])]
        text = "\n\n".join(pages)
        if not re.sub(r"\[page \d+\]|\s", "", text):
            return f"{p.name} has no text layer (it's scanned images); open it and use read_screen_text instead."
        return f"{p.name}: {len(reader.pages)} pages\n\n{text}"
    import zipfile
    from xml.etree import ElementTree
    with zipfile.ZipFile(p) as z:
        if suffix == ".docx":
            names = ["word/document.xml"]
        else:  # .pptx: slides in order
            names = sorted((n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                           key=lambda n: int(re.search(r"(\d+)", n.rsplit("/", 1)[1]).group(1)))
        parts = []
        for i, name in enumerate(names):
            root = ElementTree.fromstring(z.read(name))
            paras = []
            for para in root.iter():
                if para.tag.endswith("}p"):
                    t = "".join(node.text or "" for node in para.iter() if node.tag.endswith("}t"))
                    if t.strip():
                        paras.append(t)
            parts.append((f"[slide {i + 1}]\n" if suffix == ".pptx" else "") + "\n".join(paras))
    return "\n\n".join(parts)


def read_file(path: str) -> str:
    p = _resolve(path)
    if p.suffix.lower() in (".pdf", ".docx", ".pptx") and p.is_file():
        try:
            return _truncate(_document_text(p), 30000)
        except Exception as e:
            return f"Could not read {p.name}: {type(e).__name__}: {e}"
    if p.suffix.lower() in (".xlsx", ".png", ".jpg", ".jpeg", ".zip", ".exe"):
        return f"{p.name} is a binary file; open it with open_path, or use PowerShell to inspect it."
    try:
        return _truncate(p.read_text(encoding="utf-8", errors="replace"), 30000)
    except OSError as e:
        return f"Could not read {p}: {e}"


def write_file(path: str, content: str, append: bool = False) -> str:
    p = _resolve(path)
    verb = "append to" if append else ("overwrite" if p.exists() else "create")
    if not safety.allow(f"{verb} the file {p} ({len(content)} characters)"):
        return "The user declined."
    p.parent.mkdir(parents=True, exist_ok=True)
    note = ""
    if p.exists() and not append:
        backups = DATA / "backups"
        backups.mkdir(exist_ok=True)
        dest = backups / f"{_dt.datetime.now():%Y%m%d-%H%M%S}_{p.name}"
        shutil.copy2(p, dest)
        note = f" The previous version was backed up to {dest}."
    with open(p, "a" if append else "w", encoding="utf-8") as f:
        f.write(content)
    return f"Wrote {len(content)} characters to {p}.{note}"


def open_path(path: str) -> str:
    p = _resolve(path)
    if not p.exists():
        return f"Path not found: {p}"
    os.startfile(str(p))
    return f"Opened {p}."


class _SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [("hwnd", ctypes.c_void_p), ("wFunc", ctypes.c_uint), ("pFrom", ctypes.c_wchar_p),
                ("pTo", ctypes.c_wchar_p), ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", ctypes.c_int),
                ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", ctypes.c_wchar_p)]


def _protected(p: Path) -> bool:
    resolved = str(p.resolve()).rstrip("\\").lower()
    roots = {str(Path.home()).lower(), os.environ.get("WINDIR", r"C:\Windows").lower(),
             os.environ.get("ProgramFiles", r"C:\Program Files").lower(),
             os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)").lower(),
             os.environ.get("ProgramData", r"C:\ProgramData").lower(), str(Path(__file__).parent).lower()}
    roots |= {v.lower() for v in KNOWN_FOLDERS.values()}
    return resolved in roots or len(Path(resolved).parts) <= 1


def delete_path(path: str) -> str:
    """Move a file or folder to the Recycle Bin (recoverable)."""
    p = _resolve(path)
    if not p.exists():
        return f"Path not found: {p}"
    danger = None
    if _protected(p):
        danger = "it's a whole system or personal folder, not a single item"
    drive_type = ctypes.windll.kernel32.GetDriveTypeW(p.anchor or None)
    if drive_type in (2, 4):  # removable / network drives have no Recycle Bin
        danger = "that drive has no Recycle Bin, so the delete is permanent"
    if not safety.allow(f"move {p} to the Recycle Bin", danger):
        return "The user declined."
    op = _SHFILEOPSTRUCTW(None, 3, str(p) + "\0", None, 0x40 | 0x10 | 0x4 | 0x400, 0, None, None)
    rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if rc or op.fAnyOperationsAborted or p.exists():
        return f"Couldn't delete {p} (error {rc}). It may be open in another program."
    return f"Moved {p} to the Recycle Bin."


# ---------------------------------------------------------------------------
# Screen, mouse, keyboard, windows
# ---------------------------------------------------------------------------
def take_screenshot() -> dict:
    """Returns an image marker so the model can see the screen (handled by brain.py)."""
    global _screen_scale
    img = ImageGrab.grab(all_screens=False)
    max_w = 1366
    _screen_scale = img.width / max_w if img.width > max_w else 1.0
    if _screen_scale != 1.0:
        img = img.resize((max_w, int(img.height / _screen_scale)))
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=70)
    return {
        "__image__": base64.b64encode(buf.getvalue()).decode(),
        "media_type": "image/jpeg",
        "note": f"Screenshot is {img.width}x{img.height}. Give click coordinates in these pixels.",
    }


def _ocr_target(window: str):
    """(region, error): the screen area to read, or an error if the window isn't there."""
    if not window:
        return None, ""
    import pygetwindow as gw
    wins = [w for w in gw.getAllWindows() if window.lower() in w.title.lower() and w.title.strip() and w.width > 50]
    if not wins:
        return None, f"No window titled like '{window}'."
    w = wins[0]
    if w.isMinimized:
        w.restore()
        time.sleep(0.4)
    screen = ImageGrab.grab(all_screens=False).size
    left, top = max(0, w.left), max(0, w.top)
    right, bottom = min(screen[0], w.left + w.width), min(screen[1], w.top + w.height)
    return (left, top, right, bottom), ""


def read_screen_text(window: str = "") -> str:
    """Windows OCR of the screen (or one window): every line of text with its position."""
    global _screen_scale
    import ocr
    region, err = _ocr_target(window)
    if err:
        return err
    width = ImageGrab.grab(all_screens=False).width
    _screen_scale = width / 1366 if width > 1366 else 1.0  # same coordinates as take_screenshot
    lines = ocr.read(region=region)
    if not lines:
        return "No text found on the screen."
    out = [f"{ln.text}  @({int(ln.center[0] / _screen_scale)},{int(ln.center[1] / _screen_scale)})" for ln in lines]
    return _truncate("Text on screen, with click coordinates (screenshot pixels):\n" + "\n".join(out), 9000)


def click_text(text: str, button: str = "left", clicks: int = 1, occurrence: int = 1, window: str = "") -> str:
    """Find text on the screen with OCR and click it."""
    import ocr
    region, err = _ocr_target(window)
    if err:
        return err
    hits = ocr.find(ocr.read(region=region), text)
    if not hits:
        return f"Couldn't find '{text}' on the screen. Try read_screen_text or take_screenshot."
    if occurrence > len(hits):
        return f"'{text}' appears only {len(hits)} time(s)."
    found, x, y = hits[occurrence - 1]
    pyautogui.click(x, y, clicks=max(1, int(clicks)), button=button)
    more = f" ({len(hits)} matches; clicked number {occurrence})" if len(hits) > 1 else ""
    return f"Clicked '{found}' at ({x},{y}) screen pixels{more}."


def _real(x, y):
    return int(x * _screen_scale), int(y * _screen_scale)


def mouse_click(x: int, y: int, button: str = "left", clicks: int = 1) -> str:
    rx, ry = _real(x, y)
    pyautogui.click(rx, ry, clicks=clicks, button=button)
    return f"Clicked {button} x{clicks} at ({x}, {y})."


def mouse_move(x: int, y: int) -> str:
    pyautogui.moveTo(*_real(x, y), duration=0.15)
    return f"Moved the mouse to ({x}, {y})."


def mouse_drag(x1: int, y1: int, x2: int, y2: int) -> str:
    pyautogui.moveTo(*_real(x1, y1))
    pyautogui.dragTo(*_real(x2, y2), duration=0.4, button="left")
    return f"Dragged from ({x1}, {y1}) to ({x2}, {y2})."


def scroll(amount: int) -> str:
    pyautogui.scroll(int(amount) * 120 if abs(int(amount)) < 30 else int(amount))
    return f"Scrolled {amount}."


def type_text(text: str, press_enter: bool = False) -> str:
    # Clipboard paste handles Unicode reliably, unlike key-by-key typing.
    try:
        old = pyperclip.paste()
    except Exception:
        old = ""
    pyperclip.copy(text)
    pyautogui.hotkey("ctrl", "v")
    if press_enter:
        time.sleep(0.05)
        pyautogui.press("enter")
    threading.Timer(0.6, lambda: pyperclip.copy(old)).start()
    return f"Typed {len(text)} characters."


def press_keys(keys: list[str]) -> str:
    keys = [{"windows": "win", "control": "ctrl", "escape": "esc", "return": "enter"}.get(k.lower(), k.lower())
            for k in keys]
    if len(keys) == 1:
        pyautogui.press(keys[0])
    else:
        pyautogui.hotkey(*keys)
    return f"Pressed {'+'.join(keys)}."


def list_windows() -> str:
    import pygetwindow as gw
    titles = [w.title for w in gw.getAllWindows() if w.title.strip() and w.visible and w.width > 50]
    seen, out = set(), []
    for t in titles:
        if t not in seen and t not in ("Program Manager", "Windows Input Experience"):
            seen.add(t)
            out.append(f"- {t}")
    return "Open windows:\n" + "\n".join(out) if out else "No open windows."


def window_control(title: str, action: str) -> str:
    import pygetwindow as gw
    matches = [w for w in gw.getAllWindows() if title.lower() in w.title.lower() and w.title.strip()]
    if not matches:
        return f"No window with '{title}' in its title. Use list_windows to see them."
    w = matches[0]
    try:
        if action == "focus":
            if w.isMinimized:
                w.restore()
            pyautogui.press("alt")  # lets Windows hand focus to another app
            w.activate()
        elif action == "minimize":
            w.minimize()
        elif action == "maximize":
            w.maximize()
        elif action == "restore":
            w.restore()
        elif action == "close":
            w.close()
        else:
            return f"Unknown window action {action}."
    except Exception as e:
        if action != "focus":
            return f"Couldn't {action} '{w.title}': {e}"
        w.minimize()
        w.restore()
    return f"{action.title()}d '{w.title}'." if action != "focus" else f"Focused '{w.title}'."


def media_control(action: str) -> str:
    key = {"play_pause": "playpause", "next": "nexttrack", "previous": "prevtrack", "stop": "stop",
           "volume_up": "volumeup", "volume_down": "volumedown", "mute": "volumemute"}.get(action)
    if not key:
        return f"Unknown media action {action}."
    pyautogui.press(key, presses=5 if action.startswith("volume_") else 1)
    return f"Media: {action}."


def _speakers():
    """The default speakers' volume control (Windows Core Audio), or None."""
    try:
        import comtypes
        comtypes.CoInitialize()  # once per thread; harmless if already done
        from pycaw.pycaw import AudioUtilities
        return AudioUtilities.GetSpeakers().EndpointVolume
    except Exception as e:
        log.debug("volume control unavailable: %s", e)
        return None


def volume_text() -> str:
    v = _speakers()
    if v is None:
        return ""
    return f"{round(v.GetMasterVolumeLevelScalar() * 100)}%" + (" (muted)" if v.GetMute() else "")


def set_volume(percent: int) -> str:
    percent = max(0, min(100, int(percent)))
    v = _speakers()
    if v is not None:
        v.SetMasterVolumeLevelScalar(percent / 100, None)
        if percent and v.GetMute():
            v.SetMute(0, None)
        return f"Volume set to {percent}%."
    pyautogui.press("volumedown", presses=50, interval=0.005)
    if percent:
        pyautogui.press("volumeup", presses=round(percent / 2), interval=0.005)
    return f"Volume set to about {percent}%."


def clipboard(action: str, text: str = "", number: int = 0, query: str = "") -> str:
    from clipboard_history import HISTORY
    if action == "get":
        return "Clipboard contents:\n" + _truncate(pyperclip.paste())
    if action == "history":
        return HISTORY.history(query)
    if action == "restore":
        return HISTORY.restore(number, query)
    if action == "clear_history":
        return HISTORY.clear()
    pyperclip.copy(text)
    return "Copied to clipboard."


def wait(seconds: float) -> str:
    seconds = max(0.2, min(float(seconds), 30))
    time.sleep(seconds)
    return f"Waited {seconds:g} s."


# ---------------------------------------------------------------------------
# Memory & routines
# ---------------------------------------------------------------------------
def remember(fact: str) -> str:
    return MEMORY.add(fact) if MEMORY else "Memory isn't available."


def forget(which: str) -> str:
    return MEMORY.remove(which) if MEMORY else "Memory isn't available."


def schedule_routine(text: str, kind: str = "reminder", at: str | None = None, in_minutes: float | None = None,
                     daily_time: str | None = None, days=None, every_minutes: float | None = None) -> str:
    if not ROUTINES:
        return "Routines aren't available."
    try:
        r = ROUTINES.add(text, kind, at=at, in_minutes=in_minutes, daily_time=daily_time, days=days,
                         every_minutes=every_minutes)
    except (ValueError, KeyError) as e:
        return f"Couldn't schedule that: {e}"
    return "Scheduled " + ROUTINES.describe(r)


def list_routines() -> str:
    return ROUTINES.list_text() if ROUTINES else "Routines aren't available."


def cancel_routine(routine_id: int) -> str:
    return ROUTINES.remove(routine_id) if ROUTINES else "Routines aren't available."


# ---------------------------------------------------------------------------
# Messages & calls (the work happens in messaging.py)
# ---------------------------------------------------------------------------
def read_messages(app: str = "", contact: str = "", limit: int = 10) -> str:
    import messaging
    return messaging.read_messages(app, contact, limit)


def whatsapp_unread_chats(limit: int = 10) -> str:
    import messaging
    return messaging.whatsapp_unread(limit)


def whatsapp_read_chat(chat: str, count: int = 10) -> str:
    import messaging
    return messaging.whatsapp_read_chat(chat, count)


def send_message(to: str, text: str, app: str = "whatsapp") -> str:
    import messaging
    app = (app or "whatsapp").strip().lower()
    if app in ("sms", "text", "phone", "message", "messages"):
        return messaging.sms_send(to, text)
    if app != "whatsapp":
        return (f"I can only send WhatsApp messages and SMS so far, not {app}. For {app}, use the screen: "
                "open the app, take_screenshot, click the chat, type_text, press Enter.")
    return messaging.whatsapp_send(to, text)


def make_call(to: str, via: str = "whatsapp", video: bool = False) -> str:
    import messaging
    via = (via or "whatsapp").strip().lower()
    if via in ("phone", "sim", "normal", "mobile", "cellular", "phone link"):
        return messaging.phone_call(to)
    return messaging.whatsapp_call(to, bool(video))


def send_to_phone(text: str = "", path: str = "", screenshot: bool = False) -> str:
    if TELEGRAM is None or not TELEGRAM.ready:
        return TELEGRAM.setup_hint() if TELEGRAM else "Telegram isn't available."
    done = []
    if screenshot:
        img = ImageGrab.grab(all_screens=False)
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="JPEG", quality=85)
        done.append(TELEGRAM.send_photo(buf.getvalue(), text if not path else ""))
    if path:
        p = _resolve(path)
        if not p.is_file():
            return f"No file at {p}."
        done.append(TELEGRAM.send_file(p, text if not screenshot else ""))
    if text and not (path or screenshot):
        done.append("Sent the text to your phone." if TELEGRAM.send(text) else "Couldn't reach Telegram.")
    return " ".join(done) or "Nothing to send: give text, a file path or screenshot=true."


def check_email(unread_only: bool = True, limit: int = 10, search: str = "") -> str:
    import mail_calendar
    return mail_calendar.check_email(unread_only, limit, search)


def read_email(email_id: str) -> str:
    import mail_calendar
    return mail_calendar.read_email(email_id)


def get_calendar(day: str = "today", days: int = 1) -> str:
    import mail_calendar
    return mail_calendar.get_calendar(day, days)


def focus_mode(action: str = "start", minutes: float = 25, pomodoro: bool = False, block: list | None = None,
               allow: list | None = None, work_minutes: float = 25, break_minutes: float = 5) -> str:
    if FOCUS is None:
        return "Focus mode isn't available."
    if action == "stop":
        return FOCUS.stop()
    if action == "status":
        return FOCUS.status()
    return FOCUS.start(minutes, pomodoro, block, allow, work_minutes, break_minutes)


def watch(kind: str, target: str = "", value: str = "", interval_minutes: float = 5) -> str:
    if WATCHERS is None:
        return "Watchers aren't available."
    return WATCHERS.add(kind, target, value, interval_minutes)


def list_watches() -> str:
    return WATCHERS.list() if WATCHERS else "Watchers aren't available."


def cancel_watch(watch_id: str) -> str:
    return WATCHERS.cancel(watch_id) if WATCHERS else "Watchers aren't available."


def set_language(language: str) -> str:
    import languages
    return languages.set_language(language)


def search_past_conversations(query: str = "", days: float = 30, date: str = "") -> str:
    import conversations
    found = conversations.search(query, days, date)
    facts = MEMORY.search(query, 8) if MEMORY is not None and query.strip() and not date else []
    if facts:
        found = "Saved facts that match:\n" + "\n".join(f"- {f['text']}" for f in facts) + "\n\n" + found
    return found


def forget_past_conversations(days: float = 0) -> str:
    import conversations
    return conversations.forget(days)


def connect_google(action: str = "connect") -> str:
    import google_account as google
    if action == "disconnect":
        return google.sign_out()
    if action == "status":
        return google.status()
    try:
        return google.start_sign_in(lambda result: NOTIFY(result) if NOTIFY else log.info("google: %s", result))
    except google.GoogleError as e:
        return str(e)


def presence(action: str = "status") -> str:
    return PRESENCE.configure(action) if PRESENCE else "Presence detection isn't available."


def recorder(action: str = "status", title: str = "", source: str = "both", query: str = "", days: float = 0) -> str:
    global RECORDER
    import recorder as rec
    if action == "search":
        return rec.search(query, days)
    if RECORDER is None:
        RECORDER = rec.Recorder(notify=NOTIFY)
    if action == "start":
        return RECORDER.start(title, source)
    if action == "stop":
        return RECORDER.stop()
    if action == "summarize":
        return RECORDER.summarize_again(title or query)
    return RECORDER.status()


def recognize_song() -> str:
    import song_id
    return song_id.recognize()


def interpreter(action: str = "start", languages: list | str | None = None) -> str:
    import interpreter as interp
    it = interp.INTERPRETER
    if action == "start":
        return it.start(languages)
    if action == "stop":
        return it.stop()
    return it.status()


def deadlines(action: str = "list", title: str = "", due: str = "", which: str = "") -> str:
    from deadlines import DEADLINES
    if action == "scan":
        return DEADLINES.scan()
    if action == "add":
        return DEADLINES.add(title, due)
    if action == "done":
        return DEADLINES.mark_done(which or title)
    if action == "remove":
        return DEADLINES.remove(which or title)
    if action in ("auto_scan_on", "auto_scan_off"):
        return DEADLINES.set_auto(action == "auto_scan_on")
    return DEADLINES.list_upcoming()


def wellbeing(action: str = "screen_time", period: str = "today") -> str:
    global WELLBEING
    if WELLBEING is None:
        import wellbeing as wb
        WELLBEING = wb.Wellbeing(say=lambda t: NOTIFY(t) if NOTIFY else None)
    return WELLBEING.configure(action, period)


def image(action: str = "create", description: str = "", size: str = "landscape", wallpaper: bool = False,
          path: str = "") -> str:
    import imagegen
    if action == "set_wallpaper":
        return imagegen.set_wallpaper(path)
    return imagegen.create(description, size, wallpaper)


def skills(action: str = "list", request: str = "", name: str = "") -> str:
    import skills as learnt
    if action == "create":
        return learnt.create(request, name) if request else "Say what the new skill should do."
    if action == "approve":
        return learnt.approve(name)
    if action == "reject":
        return learnt.reject(name)
    if action == "remove":
        return learnt.remove(name)
    if action == "show":
        return learnt.show(name)
    return learnt.list_skills()


def gestures(action: str = "status") -> str:
    return GESTURES.configure(action) if GESTURES else "Gesture control isn't available."


def look(question: str = ""):
    import camera
    return camera.look(question)


def study(action: str = "quiz", source: str = "", deck: str = "", count: int = 15, pages: str = "",
          card_id: int = 0, grade: str = "") -> str:
    import study as tutor
    return tutor.study(action, source, deck, count, pages, card_id, grade)


def voice_id(action: str) -> str:
    if VOICE_ID is None:
        return "Voice ID isn't available."
    if action == "learn":
        VOICE_ID.reset()
        VOICE_ID.learn(5)
        return ("Learning the owner's voice from their next 5 spoken commands (only the owner should talk to you "
                "meanwhile). Tell them to just keep talking to you normally.")
    if action == "forget":
        VOICE_ID.reset()
        return "Forgot the owner's voice: until it's learnt again, anyone's voice is treated as the owner's."
    if action == "record":  # the thorough way: a guided recording of ~25 varied phrases, in its own window
        script = Path(__file__).resolve().parent / "voice_enroll.py"
        subprocess.Popen([sys.executable, str(script)], cwd=str(script.parent),
                         creationflags=subprocess.CREATE_NEW_CONSOLE)
        return ("Opened the guided voice recording in a new window: the owner reads about 25 short phrases there "
                "(about 5 minutes) and I switch to the new voiceprint at the end. Tell them to follow that window.")
    return VOICE_ID.status()


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------
def _schema(props: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": props, "required": required}


S, I, B, N = {"type": "string"}, {"type": "integer"}, {"type": "boolean"}, {"type": "number"}


def _enum(*values):
    return {"type": "string", "enum": list(values)}


TOOLS = [
    # --- system ---
    {"name": "run_powershell", "description": "Run any PowerShell command on the Windows laptop and get its output. The most general tool: installs (winget install -e --id <id> --silent --accept-package-agreements --accept-source-agreements), Wi-Fi/Bluetooth/display settings, moving/renaming/zipping files, processes, git, scripts... Never use it to delete files (use delete_path, which is recoverable).",
     "input_schema": _schema({"command": S, "timeout_seconds": I}, ["command"])},
    {"name": "open_app", "description": "Open an installed application by name (e.g. 'chrome', 'spotify', 'calculator', 'settings', 'vscode', 'whatsapp', or any Start-menu app name).",
     "input_schema": _schema({"name": S}, ["name"])},
    {"name": "close_app", "description": "Close a running application by name or process name (e.g. 'chrome', 'notepad', 'spotify').",
     "input_schema": _schema({"process_name": S}, ["process_name"])},
    {"name": "system_info", "description": "Date/time, uptime, battery, volume, CPU, RAM, disk, Wi-Fi network and top processes.",
     "input_schema": _schema({}, [])},
    {"name": "power_action", "description": "Lock, sleep, sign out, shut down or restart the PC (shutdown/restart wait 30 s), or cancel a pending shutdown.",
     "input_schema": _schema({"action": _enum("lock", "sleep", "sign_out", "shutdown", "restart", "cancel_shutdown")}, ["action"])},
    # --- web ---
    {"name": "web_search", "description": "Search the web and get result titles, links and snippets to read yourself. Use for any current fact, price, score, release, how-to, or anything you're unsure about.",
     "input_schema": _schema({"query": S, "max_results": I}, ["query"])},
    {"name": "read_webpage", "description": "Download a web page and return its readable text (to answer from it, summarise it, or follow up on a search result).",
     "input_schema": _schema({"url": S, "max_chars": I}, ["url"])},
    {"name": "get_weather", "description": "Current weather and 3-day forecast for a city (e.g. 'Chennai', 'Paris, France'). For the user's own city use 'here'.",
     "input_schema": _schema({"location": S}, ["location"])},
    {"name": "get_news", "description": "Latest news headlines, optionally about a topic (e.g. 'ISRO', 'cricket', 'stock market').",
     "input_schema": _schema({"topic": S, "max_items": I}, [])},
    {"name": "open_url", "description": "Open a website, or a URI like ms-settings:bluetooth, mailto:, spotify:. Websites open in the browser the user is using (the one they last used or just had you open). Only pass browser ('brave', 'chrome', 'edge', 'firefox', ...) when the user names one, e.g. 'open YouTube in Brave'.",
     "input_schema": _schema({"url": S, "browser": S}, ["url"])},
    {"name": "search_web_in_browser", "description": "Show a Google search in the user's browser (for the user to look at). To answer a question yourself, use web_search instead. browser: only if the user names one.",
     "input_schema": _schema({"query": S, "browser": S}, ["query"])},
    {"name": "play_youtube", "description": "Play a song or video on YouTube (opens and starts the top result) in the browser the user is using. browser: only if the user names one.",
     "input_schema": _schema({"query": S, "browser": S}, ["query"])},
    # --- messages & calls ---
    {"name": "read_messages", "description": "New messages that arrived as Windows notifications (WhatsApp, Telegram, SMS via Phone Link, Instagram, Teams...): who wrote, in which chat, what, when. Filter by app and/or contact name.",
     "input_schema": _schema({"app": S, "contact": S, "limit": I}, [])},
    {"name": "whatsapp_unread_chats", "description": "Every WhatsApp chat with unread messages: name, how many unread, and the latest message. Doesn't open any chat.",
     "input_schema": _schema({"limit": I}, [])},
    {"name": "whatsapp_read_chat", "description": "Open a WhatsApp chat (name or phone number) and read its latest messages (marks them as read).",
     "input_schema": _schema({"chat": S, "count": I}, ["chat"])},
    {"name": "send_message", "description": "Send a message to a person or group: by WhatsApp (default; 'to' is the chat name or a phone number) or by SMS through Phone Link (app='sms'; needs a number, or a contact Phone Link knows). It reads the message back to the user and sends it unless they say stop.",
     "input_schema": _schema({"to": S, "text": S, "app": _enum("whatsapp", "sms")}, ["to", "text"])},
    {"name": "make_call", "description": "Call someone: a WhatsApp voice or video call (default; 'to' is the chat name or a number), or an ordinary phone call through Phone Link (via='phone'). It announces the call first and places it unless the user says stop.",
     "input_schema": _schema({"to": S, "via": _enum("whatsapp", "phone"), "video": B}, ["to"])},
    # --- files ---
    {"name": "list_files", "description": "List a folder's contents with sizes and dates. Supports ~ and %ENV% vars, e.g. '~/Downloads', '~/Desktop', '~/Documents'. pattern is a glob like '*.pdf'.",
     "input_schema": _schema({"path": S, "pattern": S}, [])},
    {"name": "find_files", "description": "Search a folder tree for files/folders by name (substring, or wildcard like '*.pdf' or 'resume*'). Default folder is the user's home.",
     "input_schema": _schema({"name": S, "folder": S, "max_results": I}, ["name"])},
    {"name": "read_file", "description": "Read a text file, or the text of a PDF, Word (.docx) or PowerPoint (.pptx) file (to summarise notes, explain a chapter or quiz the user).",
     "input_schema": _schema({"path": S}, ["path"])},
    {"name": "write_file", "description": "Create, overwrite or append to a text file (overwritten files are backed up first).",
     "input_schema": _schema({"path": S, "content": S, "append": B}, ["path", "content"])},
    {"name": "open_path", "description": "Open a file or folder with its default program (a PDF, a photo, a folder in Explorer...).",
     "input_schema": _schema({"path": S}, ["path"])},
    {"name": "delete_path", "description": "Delete a file or folder by moving it to the Recycle Bin (recoverable). Use this for every delete.",
     "input_schema": _schema({"path": S}, ["path"])},
    # --- screen ---
    {"name": "take_screenshot", "description": "See what's on the screen right now. Use before clicking, and again afterwards to check the result.",
     "input_schema": _schema({}, [])},
    {"name": "read_screen_text", "description": "Read all the text on the screen (or in one window, by title) instantly and offline, with each line's click coordinates. Faster and more exact than take_screenshot for reading text or finding a button or link.",
     "input_schema": _schema({"window": S}, [])},
    {"name": "click_text", "description": "Click a button, link, menu item or label by the text on it (found with OCR), e.g. 'Send', 'Sign in', 'File'. occurrence picks among several matches (top to bottom). Prefer this over mouse_click when the target has visible text.",
     "input_schema": _schema({"text": S, "button": _enum("left", "right", "middle"), "clicks": I, "occurrence": I, "window": S}, ["text"])},
    {"name": "mouse_click", "description": "Click at x,y in the pixel coordinates of the most recent screenshot.",
     "input_schema": _schema({"x": I, "y": I, "button": _enum("left", "right", "middle"), "clicks": I}, ["x", "y"])},
    {"name": "mouse_move", "description": "Hover the mouse at x,y (screenshot coordinates).",
     "input_schema": _schema({"x": I, "y": I}, ["x", "y"])},
    {"name": "mouse_drag", "description": "Drag with the left button from (x1,y1) to (x2,y2) (screenshot coordinates).",
     "input_schema": _schema({"x1": I, "y1": I, "x2": I, "y2": I}, ["x1", "y1", "x2", "y2"])},
    {"name": "scroll", "description": "Scroll the mouse wheel by notches; positive = up, negative = down (e.g. -5).",
     "input_schema": _schema({"amount": I}, ["amount"])},
    {"name": "type_text", "description": "Type text into whatever is focused.",
     "input_schema": _schema({"text": S, "press_enter": B}, ["text"])},
    {"name": "press_keys", "description": "Press a key or shortcut, e.g. ['enter'], ['ctrl','c'], ['win','d'], ['alt','tab'], ['ctrl','shift','esc'], ['f5'].",
     "input_schema": _schema({"keys": {"type": "array", "items": S}}, ["keys"])},
    {"name": "list_windows", "description": "List the titles of open windows.",
     "input_schema": _schema({}, [])},
    {"name": "window_control", "description": "Focus, minimize, maximize, restore or close a window whose title contains the given text.",
     "input_schema": _schema({"title": S, "action": _enum("focus", "minimize", "maximize", "restore", "close")}, ["title", "action"])},
    {"name": "wait", "description": "Wait a few seconds (e.g. for an app or page to load) before the next step.",
     "input_schema": _schema({"seconds": N}, ["seconds"])},
    # --- media ---
    {"name": "media_control", "description": "Control media playback (play/pause, next, previous, stop) or nudge the volume.",
     "input_schema": _schema({"action": _enum("play_pause", "next", "previous", "stop", "volume_up", "volume_down", "mute")}, ["action"])},
    {"name": "set_volume", "description": "Change the system volume to a percentage (0-100), only when the user asks "
                                          "to change it. To find out the current volume use system_info.",
     "input_schema": _schema({"percent": I}, ["percent"])},
    {"name": "clipboard", "description": "Read ('get') or set ('set', text) the clipboard. 'history' lists the last things the user copied (query filters); 'restore' copies one back (number from history, or query); 'clear_history'.",
     "input_schema": _schema({"action": _enum("get", "set", "history", "restore", "clear_history"), "text": S,
                              "number": I, "query": S}, ["action"])},
    # --- memory & routines ---
    {"name": "remember", "description": "Save a lasting fact about the user (name, how to address them, home city, preferences, people, habits, work). Use whenever they share something worth knowing next time. Never store passwords or card numbers.",
     "input_schema": _schema({"fact": S}, ["fact"])},
    {"name": "forget", "description": "Delete a remembered fact by its #number or by matching text.",
     "input_schema": _schema({"which": S}, ["which"])},
    {"name": "search_past_conversations", "description": "Search everything you remember from before this chat: every earlier conversation with the user (archived on this laptop for good), a summary of each day, and all saved facts. Use when they refer to something said before ('what did we talk about yesterday?', 'that recipe you told me last month', 'what do you know about my exam?'). query = the topic in a few keywords (empty = the day summaries and most recent exchanges); days = how far back to look (default 30; 365 or more for older things); or date = 'YYYY-MM-DD' for one day.",
     "input_schema": _schema({"query": S, "days": N, "date": S}, [])},
    {"name": "forget_past_conversations", "description": "Delete the archived conversations, only when the user asks: days=0 deletes everything, or only the last N days.",
     "input_schema": _schema({"days": N}, [])},
    {"name": "schedule_routine", "description": "Schedule a reminder or a recurring task that survives restarts. kind='reminder' just says the text at that time; kind='task' makes you carry out the text as an instruction then (e.g. 'Give me a morning briefing: weather in Chennai, top news, and my battery'). Give exactly ONE of: at ('YYYY-MM-DD HH:MM' or 'HH:MM'), in_minutes, daily_time ('HH:MM' 24h, with optional days: 'weekdays', 'weekends' or a list like ['mon','wed']), or every_minutes.",
     "input_schema": _schema({"text": S, "kind": _enum("reminder", "task"), "at": S, "in_minutes": N, "daily_time": S,
                              "days": {"type": "array", "items": S}, "every_minutes": N}, ["text", "kind"])},
    {"name": "list_routines", "description": "List scheduled reminders and routines with their numbers and next run times.",
     "input_schema": _schema({}, [])},
    {"name": "cancel_routine", "description": "Cancel a scheduled reminder/routine by its number.",
     "input_schema": _schema({"routine_id": I}, ["routine_id"])},
    {"name": "check_email", "description": "The owner's email inbox (read-only): unread emails by default, newest first, with id, date, sender, subject and the start of the text. search filters by sender or subject.",
     "input_schema": _schema({"unread_only": B, "limit": I, "search": S}, [])},
    {"name": "read_email", "description": "Read one email in full by its id from check_email (e.g. '#1234'). Read-only: it isn't marked as read.",
     "input_schema": _schema({"email_id": S}, ["email_id"])},
    {"name": "get_calendar", "description": "The owner's calendar events: day = 'today' (what's left today), 'tomorrow', 'this week' or 'YYYY-MM-DD'; days = how many days from then.",
     "input_schema": _schema({"day": S, "days": I}, [])},
    {"name": "focus_mode", "description": "Study/work focus session the user asks for ('focus for 50 minutes', 'start a pomodoro', 'study mode until 6'): a timer, distracting windows (YouTube, Instagram, Netflix, games...) minimised, message announcements held until the end. block adds words to block, allow keeps some (e.g. ['youtube'] for lectures). pomodoro=true alternates work_minutes and break_minutes. action 'stop' ends it, 'status' says what's left.",
     "input_schema": _schema({"action": _enum("start", "stop", "status"), "minutes": N, "pomodoro": B,
                              "block": {"type": "array", "items": S}, "allow": {"type": "array", "items": S},
                              "work_minutes": N, "break_minutes": N}, [])},
    {"name": "watch", "description": "'Tell me when...': keep an eye on something and tell the user once it happens. kind: download (finishes; target = folder, default Downloads), battery (value = level like '80' or 'full'), process (target = app/process name, tells when it exits), window (target = title text, tells when it appears or closes), webpage (target = URL; tells when it changes, or when value text appears/disappears; checked every interval_minutes), file (target = path; appears or changes). For repeated updates use schedule_routine instead.",
     "input_schema": _schema({"kind": _enum("download", "battery", "process", "window", "webpage", "file"),
                              "target": S, "value": S, "interval_minutes": N}, ["kind"])},
    {"name": "list_watches", "description": "What JARVIS is currently watching for ('tell me when...' requests).",
     "input_schema": _schema({}, [])},
    {"name": "cancel_watch", "description": "Stop a watcher by its number (or 'all').",
     "input_schema": _schema({"watch_id": S}, ["watch_id"])},
    {"name": "set_language", "description": "Switch the language the user speaks to you in and you answer in: english, tamil, hindi, telugu, malayalam, kannada, marathi, bengali or gujarati ('speak Tamil', 'Hindi mein baat karo', 'back to English'). Remembered across restarts.",
     "input_schema": _schema({"language": S}, ["language"])},
    {"name": "connect_google", "description": "Connect the user's Google account so you can read Gmail and Google Calendar (read-only), only when they ask ('connect my Gmail', 'sign in to Google'): 'connect' opens Google's own sign-in page in their browser; they sign in there and you never see or type a password. 'disconnect' revokes it; 'status' says what's connected.",
     "input_schema": _schema({"action": _enum("connect", "disconnect", "status")}, ["action"])},
    {"name": "presence", "description": "Webcam presence, only when the user asks: 'on' = lock the PC automatically when they've walked away (camera checks only after a minute without input, nothing saved), 'off' = stop using the camera; 'greet_on'/'greet_off' = welcome them back with what they missed while away; 'status'.",
     "input_schema": _schema({"action": _enum("on", "off", "greet_on", "greet_off", "status")}, ["action"])},
    {"name": "recorder", "description": "Record a lecture, class or meeting when the user asks ('record this lecture', 'take notes of this meeting'): source 'both' (default: microphone + the laptop's own sound, for online classes and calls), 'mic' (a room) or 'system' (only what plays on the laptop). It transcribes as it goes; 'stop' writes notes (summary, key points, deadlines, review questions, transcript) to Documents\\JARVIS Notes. 'search' finds what was said in past recordings (query, days); 'summarize' rewrites the latest notes; 'status'.",
     "input_schema": _schema({"action": _enum("start", "stop", "status", "search", "summarize"), "title": S,
                              "source": _enum("both", "mic", "system"), "query": S, "days": N}, ["action"])},
    {"name": "recognize_song", "description": "Identify the song playing ('what song is this?'): listens ~10 s to the laptop's sound, or the microphone if nothing is playing.",
     "input_schema": _schema({}, [])},
    {"name": "deadlines", "description": "Deadline tracker (assignments, exams, submissions, fees, renewals) with reminders 3 days before, the day before and on the day: 'list' upcoming ones; 'scan' finds new ones in the email, calendar and lecture notes now (when asked: 'any deadlines in my email?'); 'add' (title, due as YYYY-MM-DD or 'YYYY-MM-DD HH:MM'); 'done' / 'remove' (which = #id or words); 'auto_scan_on'/'auto_scan_off' = check the email for new deadlines every morning (only when asked).",
     "input_schema": _schema({"action": _enum("list", "scan", "add", "done", "remove", "auto_scan_on",
                                              "auto_scan_off"), "title": S, "due": S, "which": S}, ["action"])},
    {"name": "wellbeing", "description": "Screen time and health: 'screen_time' reports time per app/site (period: today, yesterday, week or YYYY-MM-DD); 'eye_breaks_on'/'eye_breaks_off' (20-20-20 reminders); 'posture_on' (webcam posture checks; they should sit up straight as you turn it on), 'calibrate', 'posture_off'; 'clear' deletes the screen-time history (only when asked); 'status'.",
     "input_schema": _schema({"action": _enum("screen_time", "eye_breaks_on", "eye_breaks_off", "posture_on",
                                              "posture_off", "calibrate", "clear", "status"), "period": S},
                             ["action"])},
    {"name": "image", "description": "Create a picture from a description ('draw a dragon over Chennai', 'make me a wallpaper of...'): action 'create' with description, size (landscape, square, portrait, wallpaper = the screen's shape) and wallpaper=true to also set it as the desktop background. 'set_wallpaper' sets an existing picture (path; empty = the last one created) as the wallpaper. Saved in Pictures\\JARVIS.",
     "input_schema": _schema({"action": _enum("create", "set_wallpaper"), "description": S,
                              "size": _enum("landscape", "square", "portrait", "wallpaper"), "wallpaper": B,
                              "path": S}, ["action"])},
    {"name": "skills", "description": "Teach yourself a new ability the user asks for ('learn to...', 'make a skill that...'): 'create' writes it from request (and an optional short name) and returns what it does; it is NOT active until the user explicitly says yes, then 'approve' (or 'reject'). 'list' learnt skills, 'show' one's code, 'remove' one (only when asked). Learnt skills appear as tools named skill_<name>.",
     "input_schema": _schema({"action": _enum("create", "approve", "reject", "list", "show", "remove"),
                              "request": S, "name": S}, ["action"])},
    {"name": "interpreter", "description": "Live two-way interpreter for talking with someone in another language ('interpret between me and him in Tamil', 'translate my conversation to Hindi'): 'start' with languages, the user's first (e.g. ['english', 'tamil']; Indian languages, French, Spanish, German, Arabic, Japanese, Chinese...). You then listen continuously and say each sentence in the other language until they say 'stop interpreting'. 'stop', 'status'.",
     "input_schema": _schema({"action": _enum("start", "stop", "status"),
                              "languages": {"type": "array", "items": S}}, ["action"])},
    {"name": "gestures", "description": "Webcam gesture control, only when the user asks: 'on' (index finger up = listen, open palm = stop/pause, thumb up/down = volume, victory = next track, swipe = next/previous slide), 'off', 'status'.",
     "input_schema": _schema({"action": _enum("on", "off", "status")}, ["action"])},
    {"name": "look", "description": "Take a photo with the webcam and look at it, only when the user asks you to look at something ('look at this', 'what am I holding?', 'read this label', 'how do I look?'). Not saved.",
     "input_schema": _schema({"question": S}, [])},
    {"name": "study", "description": "Study tutor with spaced repetition. 'make' = flashcards from source: a file path (PDF/Word/PowerPoint/text; pages like '10-25'), 'my last lecture' (a recording) or a topic, into deck (count, default 15). 'quiz' = the next due card (deck optional): ask it aloud, wait for their answer, judge it, then 'grade' it (card_id, grade), which returns the next card. 'stats' = progress, what's due, weak topics, streak. 'delete' a deck only when asked.",
     "input_schema": _schema({"action": _enum("make", "quiz", "grade", "stats", "delete"), "source": S, "deck": S,
                              "count": I, "pages": S, "card_id": I,
                              "grade": _enum("again", "hard", "good", "easy")}, ["action"])},
    {"name": "send_to_phone", "description": "Send something to the owner's phone through their Telegram bot: a message (text), a file from this laptop (path, up to 50 MB), and/or a screenshot of the screen right now.",
     "input_schema": _schema({"text": S, "path": S, "screenshot": B}, [])},
    {"name": "voice_id", "description": "Voice ID (only the owner's voice can make you do things): 'record' opens the guided voice recording (about 25 varied phrases, the thorough way: 'record my voice again', 'take my voice again', 'remember my voice clearly'), 'learn' the owner's voice again quickly from their next few spoken commands ('learn my voice'), 'status' (do you know my voice?), or 'forget' it.",
     "input_schema": _schema({"action": _enum("record", "learn", "status", "forget")}, ["action"])},
]

FUNCTIONS = {
    "run_powershell": run_powershell, "open_app": open_app, "close_app": close_app, "system_info": system_info,
    "power_action": power_action, "web_search": web_search, "read_webpage": read_webpage,
    "get_weather": get_weather, "get_news": get_news, "open_url": open_url,
    "search_web_in_browser": search_web_in_browser, "play_youtube": play_youtube, "list_files": list_files,
    "find_files": find_files, "read_file": read_file, "write_file": write_file, "open_path": open_path,
    "delete_path": delete_path, "take_screenshot": take_screenshot, "mouse_click": mouse_click,
    "mouse_move": mouse_move, "mouse_drag": mouse_drag, "scroll": scroll, "type_text": type_text,
    "press_keys": press_keys, "list_windows": list_windows, "window_control": window_control, "wait": wait,
    "media_control": media_control, "set_volume": set_volume, "clipboard": clipboard, "remember": remember,
    "forget": forget, "schedule_routine": schedule_routine, "list_routines": list_routines,
    "cancel_routine": cancel_routine, "read_messages": read_messages, "whatsapp_unread_chats": whatsapp_unread_chats,
    "whatsapp_read_chat": whatsapp_read_chat, "send_message": send_message, "make_call": make_call,
    "voice_id": voice_id, "send_to_phone": send_to_phone, "read_screen_text": read_screen_text,
    "click_text": click_text, "check_email": check_email, "read_email": read_email, "get_calendar": get_calendar,
    "focus_mode": focus_mode, "watch": watch, "list_watches": list_watches, "cancel_watch": cancel_watch,
    "set_language": set_language, "presence": presence, "connect_google": connect_google,
    "search_past_conversations": search_past_conversations, "forget_past_conversations": forget_past_conversations,
    "recorder": recorder, "recognize_song": recognize_song, "study": study, "look": look, "gestures": gestures, "interpreter": interpreter, "skills": skills, "image": image, "wellbeing": wellbeing, "deadlines": deadlines,
}

assert set(FUNCTIONS) == {t["name"] for t in TOOLS}, "every tool needs both a schema and a function"

import tools_extra as _extra  # noqa: E402  (voice style, briefing, file search, scanner, expenses...)
TOOLS += _extra.TOOLS
FUNCTIONS.update(_extra.FUNCTIONS)
import phone as _phone  # noqa: E402  (the owner's Android phone: phone_task and its phone agent's step tools)
TOOLS += _phone.TOOLS
FUNCTIONS.update(_phone.FUNCTIONS)
WORKER_ONLY = set(_phone.WORKER_ONLY)  # step tools only a worker brain (the phone agent) is given
assert set(FUNCTIONS) == {t["name"] for t in TOOLS}, "every tool needs both a schema and a function"

try:  # skills the user has taught JARVIS (skills/*.py), each a tool named skill_<name>
    import skills as _learnt
    _learnt.load_all()
except Exception:
    log.exception("couldn't load the learnt skills")


def execute(name: str, args: dict):
    fn = FUNCTIONS.get(name)
    if fn is None:
        return f"Unknown tool {name}", True
    args = {k: v for k, v in (args or {}).items() if v is not None}
    try:
        inspect.signature(fn).bind(**args)
    except TypeError as e:  # the AI's arguments don't fit (a TypeError inside the tool is a bug: logged below)
        return f"Bad arguments for {name}: {e}", True
    except ValueError:
        pass  # (no signature to check)
    try:
        return fn(**args), False
    except pyautogui.FailSafeException:
        return "Stopped: the mouse was moved into a screen corner (emergency stop).", True
    except Exception as e:  # report every tool failure back to the model instead of crashing
        if type(e) is RuntimeError or type(e).__name__ in _TOLD_ERRORS:  # "can't, because...": no stack trace
            log.warning("tool %s: %s", name, str(e)[:300])
        else:
            log.exception("tool %s failed", name)
        return f"{type(e).__name__}: {e}", True


# JARVIS's own "this can't be done because..." errors (named, so the modules needn't be imported here)
_TOLD_ERRORS = {"GoogleError", "BrokerError", "MarketError", "ChatError", "PhoneError", "SiteError", "StudioError"}
