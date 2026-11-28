"""The holo desk: JARVIS's full-screen holographic command centre.

JARVIS serves the desk itself on 127.0.0.1 (this laptop only, never the network) and opens it as an Edge or Chrome
app window with its own private profile (data/desk_browser), so it never lands in your browser's history or sync.
On it, live: a 3D orb that listens, thinks and speaks with JARVIS; the conversation, a command bar and quick
actions; the laptop's telemetry (CPU per core, memory, GPU, network, disk, battery, the busiest apps); today
(clock, weather, calendar, deadlines, routines); what JARVIS is busy with (focus, recording, background jobs,
watchers, answering mode...); recent activity (who messaged or called, never what they said); screen time and
spending this month.

Security: every request needs the desk key (data/desk.json, made once and kept across restarts, so an open desk
reconnects by itself when JARVIS restarts). The Host header must name this laptop (no DNS rebinding). Commands are
POSTs with a JSON body, the key in a header and a same-origin Origin, so no web page can give JARVIS orders.
Nothing is cached. Telemetry and the slower lookups (weather, calendar) run only while a desk is open.
"""
from __future__ import annotations

import datetime as _dt
import hmac
import itertools
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import psutil

from settings import DATA, HERE, env, log, read_json, write_json

PAGE = HERE / "holodesk.html"
KEY_FILE = DATA / "desk.json"
PROFILE = DATA / "desk_browser"
PORT = int(env("JARVIS_DESK_PORT", "47654") or 47654)
TITLE = "Holo Desk"          # the window title contains this (used to bring an open desk to the front)
FAST = 0.1                   # seconds between orb updates (state, mic level)
SLOW_EVERY = 60              # seconds between refreshes of deadlines, routines, screen time, spending
WEATHER_EVERY = 15 * 60
CALENDAR_EVERY = 5 * 60
NO_WINDOW = 0x08000000       # CREATE_NO_WINDOW: no console flash for nvidia-smi
MEDIA = {"play_pause", "next", "previous", "volume_up", "volume_down", "mute"}
STATUS = {"idle": "ONLINE", "thinking": "THINKING", "working": "EXECUTING", "listening": "LISTENING",
          "speaking": "SPEAKING", "retrying": "SWITCHING BRAINS"}


def _browser() -> str | None:
    """Edge (on every Windows 11 PC), else Chrome or Brave: they can open a page as a frameless app window."""
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    local = os.environ.get("LOCALAPPDATA", "")
    found = [env("JARVIS_DESK_BROWSER")]
    for sub in (r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe",
                r"BraveSoftware\Brave-Browser\Application\brave.exe"):
        found += [str(Path(base) / sub) for base in (pf86, pf, local) if base]
    return next((c for c in found if c and Path(c).is_file()), None)


def _launch(url: str) -> str:
    """Open the desk as a frameless app window with its own private profile (kept out of the browser's history
    and sync). Returns the browser's name."""
    exe = _browser()
    if not exe:
        webbrowser.open(url)
        return "default browser"
    PROFILE.mkdir(parents=True, exist_ok=True)
    subprocess.Popen([exe, f"--app={url}", f"--user-data-dir={PROFILE}", "--start-maximized", "--no-first-run",
                      "--no-default-browser-check", "--disable-sync", "--disable-extensions",
                      "--disable-background-networking", "--disable-component-update",
                      "--disable-features=Translate"], close_fds=True, creationflags=NO_WINDOW)
    return Path(exe).stem


def _short_gpu(name: str) -> str:
    return re.sub(r"\s*(?:NVIDIA|GeForce|Laptop GPU|\d+GB)\s*", " ", name).strip() or name


# ======================================================================================================
# Telemetry: sampled once a second, only while a desk is open
# ======================================================================================================
class Telemetry:
    def __init__(self, active):
        self.active = active  # () -> bool: is a desk open?
        self.data: dict = {}
        self.cpu_hist: deque = deque(maxlen=90)
        self.down_hist: deque = deque(maxlen=90)
        self.up_hist: deque = deque(maxlen=90)
        self._wake = threading.Event()
        self._started = False

    def wake(self):
        if not self._started:
            self._started = True
            threading.Thread(target=self._loop, name="desk-telemetry", daemon=True).start()
        self._wake.set()

    def _loop(self):
        last = None
        tick = 0
        extra: dict = {"procs": [], "gpu": None, "volume": "", "disk": None}
        psutil.cpu_percent(percpu=True)
        while True:
            if not self.active():
                self._wake.wait(30)
                self._wake.clear()
                last = None
                continue
            start = time.time()
            try:
                if tick % 3 == 0:
                    extra["procs"] = self._top()
                if tick % 5 == 0:
                    extra.update(gpu=self._gpu(), volume=self._volume(), disk=self._disk())
                last = self._sample(last, extra)
            except Exception:
                log.exception("holo desk: telemetry failed")
                time.sleep(2)
            tick += 1
            time.sleep(max(0.2, 1.0 - (time.time() - start)))

    def _sample(self, last, extra: dict):
        now = time.time()
        cores = psutil.cpu_percent(percpu=True)
        cpu = sum(cores) / max(1, len(cores))
        vm = psutil.virtual_memory()
        net = psutil.net_io_counters()
        try:
            dio = psutil.disk_io_counters()
        except Exception:
            dio = None
        down = up = rd = wr = 0.0
        if last:
            dt = max(0.2, now - last[0])
            down = max(0.0, (net.bytes_recv - last[1].bytes_recv) / dt)
            up = max(0.0, (net.bytes_sent - last[1].bytes_sent) / dt)
            if dio and last[2]:
                rd = max(0.0, (dio.read_bytes - last[2].read_bytes) / dt)
                wr = max(0.0, (dio.write_bytes - last[2].write_bytes) / dt)
        self.cpu_hist.append(round(cpu, 1))
        self.down_hist.append(round(down))
        self.up_hist.append(round(up))
        battery = None
        try:
            b = psutil.sensors_battery()
            if b:
                secs = b.secsleft if isinstance(b.secsleft, (int, float)) and b.secsleft > 0 else None
                battery = {"pct": round(b.percent), "plugged": bool(b.power_plugged), "secs": secs}
        except Exception:
            pass
        self.data = {
            "cpu": round(cpu, 1), "cores": [round(c) for c in cores], "cpu_hist": list(self.cpu_hist),
            "ram": {"pct": round(vm.percent, 1), "used": vm.used, "total": vm.total},
            "net": {"down": round(down), "up": round(up), "down_hist": list(self.down_hist),
                    "up_hist": list(self.up_hist)},
            "io": {"read": round(rd), "write": round(wr)},
            "battery": battery, "uptime": round(now - psutil.boot_time()),
            "procs": extra["procs"], "gpu": extra["gpu"], "volume": extra["volume"], "disk": extra["disk"],
        }
        return now, net, dio

    @staticmethod
    def _top() -> list[dict]:
        """The busiest apps, all of an app's processes added together (Chrome has dozens)."""
        ncpu = psutil.cpu_count() or 1
        apps: dict[str, list] = {}
        for p in psutil.process_iter(["name", "memory_info"]):  # cached objects, so cpu_percent = since last pass
            if p.pid == 0:
                continue
            try:
                cpu = p.cpu_percent(None) / ncpu
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
            name = re.sub(r"\.exe$", "", p.info.get("name") or "?", flags=re.I)
            mem = p.info["memory_info"].rss if p.info.get("memory_info") else 0
            a = apps.setdefault(name, [0.0, 0, 0])
            a[0] += cpu
            a[1] += mem
            a[2] += 1
        top = sorted(apps.items(), key=lambda kv: (-round(kv[1][0], 1), -kv[1][1]))[:7]
        return [{"name": n, "cpu": round(c, 1), "mem": m, "n": k} for n, (c, m, k) in top]

    @staticmethod
    def _gpu() -> dict | None:
        """The NVIDIA GPU's load, memory and temperature, only on mains power (asking would wake a sleeping
        laptop GPU and cost battery)."""
        exe = shutil.which("nvidia-smi")
        if not exe:
            return None
        try:
            b = psutil.sensors_battery()
            if b and not b.power_plugged:
                return {"name": "GPU", "sleeping": True}
            out = subprocess.run([exe, "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
                                  "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=4,
                                 creationflags=NO_WINDOW).stdout.strip().splitlines()
            name, util, used, total, temp = [x.strip() for x in out[0].split(",")]
            return {"name": _short_gpu(name), "util": float(util), "mem_used": float(used),
                    "mem_total": float(total), "temp": float(temp)}
        except Exception:
            return None

    @staticmethod
    def _volume() -> str:
        try:
            import tools
            return tools.volume_text()
        except Exception:
            return ""

    @staticmethod
    def _disk() -> dict | None:
        try:
            d = psutil.disk_usage(os.environ.get("SystemDrive", "C:") + "\\")
            return {"pct": round(d.percent, 1), "free": d.free, "total": d.total}
        except Exception:
            return None


# ======================================================================================================
# The slower panels: today, routines, deadlines, screen time, spending (every minute while open)
# ======================================================================================================
def _weather() -> dict:
    import briefing
    import tools
    city = briefing._city()
    if not city:
        return {"city": ""}
    w = tools.get_weather(city)
    now = re.search(r"Now: ([^,]+), ([\d.-]+)°C \(feels ([\d.-]+)°C\), humidity (\d+)%, wind ([\d.]+) km/h", w)
    today = re.search(r"Today: ([^,]+), ([\d.-]+)–([\d.-]+)°C, rain chance (\d+)%", w)
    place = re.search(r"Weather for ([^,(]+)", w)
    if not now:
        return {"city": city, "error": True}
    out = {"city": (place.group(1) if place else city).strip(), "now": now.group(1), "temp": float(now.group(2)),
           "feels": float(now.group(3)), "humidity": int(now.group(4)), "wind": float(now.group(5))}
    if today:
        out.update(lo=float(today.group(2)), hi=float(today.group(3)), rain=int(today.group(4)))
    return out


def _calendar() -> dict:
    import google_account
    import mail_calendar
    if not (google_account.connected() or mail_calendar.ICS_URLS):
        return {"setup": False}
    now = _dt.datetime.now().astimezone()
    evs = mail_calendar.events(now - _dt.timedelta(hours=1), now + _dt.timedelta(days=2))
    out = []
    for e in evs:
        end = e.get("end")
        if isinstance(end, _dt.datetime) and end.astimezone() < now:
            continue
        out.append({"title": e["title"][:80], "start": e["start"].isoformat(), "all_day": bool(e.get("all_day")),
                    "where": (e.get("where") or "")[:60]})
    return {"setup": True, "events": out[:6]}


def _deadlines() -> list[dict]:
    import deadlines
    data = read_json(deadlines.FILE, {"items": []})
    today = _dt.date.today()
    out = []
    for it in data.get("items", []):
        if it.get("done"):
            continue
        due = _dt.datetime.fromisoformat(it["due"])
        days = (due.date() - today).days
        if days >= -7:
            out.append({"title": it["title"][:90], "due": due.isoformat(), "time": bool(it.get("has_time")),
                        "days": days})
    out.sort(key=lambda x: x["due"])
    return out[:8]


def _routines(app) -> list[dict]:
    import routines as R
    if app is not None and getattr(app, "routines", None) is not None:
        with app.routines.lock:
            items = [dict(r) for r in app.routines.items]
    else:
        items = read_json(R.ROUTINES_FILE, {}).get("routines", [])
    items = [r for r in items if r.get("next")]
    items.sort(key=lambda r: r["next"])
    return [{"id": r["id"], "kind": r["kind"], "text": r["text"][:90], "next": r["next"],
             "every": R.describe_schedule(r["schedule"])} for r in items[:8]]


def _screen_time() -> dict | None:
    import tools
    import wellbeing
    if not wellbeing.TRACK:
        return None
    today = _dt.date.today()
    w = tools.WELLBEING
    usage = None
    for _ in range(3):  # the wellbeing thread may be adding to it right now
        try:
            if w is not None and getattr(w, "_today", None) == today:
                usage = {"apps": dict(w._usage.get("apps") or {}), "hours": list(w._usage.get("hours") or [])}
            else:
                usage = read_json(wellbeing._day_file(today), {})
            break
        except RuntimeError:
            time.sleep(0.05)
    usage = usage or {}
    apps = usage.get("apps") or {}
    hours = (list(usage.get("hours") or []) + [0] * 24)[:24]
    yesterday = read_json(wellbeing._day_file(today - _dt.timedelta(days=1)), {})
    top = sorted(apps.items(), key=lambda kv: -kv[1])[:6]
    return {"total": round(sum(apps.values())), "top": [[n, round(s)] for n, s in top],
            "hours": [round(h) for h in hours], "yesterday": round(sum((yesterday.get("apps") or {}).values()))}


def _spending() -> dict:
    import expenses
    data = expenses._load()
    today = _dt.date.today()
    start = today.replace(day=1).isoformat()
    items = [i for i in data.get("items", []) if i.get("date", "") >= start]
    cats: dict[str, float] = {}
    for i in items:
        cats[i.get("category", "other")] = cats.get(i.get("category", "other"), 0) + float(i.get("amount", 0))
    return {"symbol": expenses.SYMBOL, "total": round(sum(cats.values()), 2),
            "today": round(sum(float(i.get("amount", 0)) for i in items if i.get("date") == today.isoformat()), 2),
            "count": len(items), "budget": (data.get("budgets") or {}).get("total"),
            "cats": sorted([[c, round(v, 2)] for c, v in cats.items()], key=lambda kv: -kv[1])[:6]}


def _markets() -> dict:
    import market
    return market.desk()


def _leads() -> dict:
    import marketing
    return marketing.desk()


# ======================================================================================================
# The desk
# ======================================================================================================
class HoloDesk:
    def __init__(self, app=None, port: int = PORT):
        """app: the running JarvisApp (None for a stand-alone test)."""
        self.app = app
        self.want_port = port
        self.port = 0
        self.key = self._load_key()
        self.viewers = 0
        self.transcript: deque = deque(maxlen=160)
        self._ids = itertools.count(1)
        self._lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None
        self._close_gen = 0
        self._stopping = False
        self.telemetry = Telemetry(active=lambda: self.viewers > 0)
        self.slow: dict = {}
        self.slow_version = 0
        self._slow_wake = threading.Event()
        self._slow_started = False
        self._cache: dict[str, tuple[float, object]] = {}

    # ---------- key ----------
    @staticmethod
    def _load_key() -> str:
        key = str(read_json(KEY_FILE, {}).get("key") or "")
        if len(key) < 32:
            key = secrets.token_urlsafe(32)
            try:
                write_json(KEY_FILE, {"key": key})
            except OSError as e:
                log.warning("holo desk: couldn't save its key (%s); an open desk won't survive a restart", e)
        return key

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/?k={self.key}"

    # ---------- server ----------
    def start(self):
        """Start serving (once). Called on the first open, so nothing listens until the desk is wanted."""
        with self._lock:
            if self._server is not None:
                return
            handler = type("DeskHandler", (_Handler,), {"desk": self})
            server = None
            for port in (self.want_port, 0):  # the usual port, or any free one if something else has it
                try:
                    server = _Server(("127.0.0.1", port), handler)
                    break
                except OSError as e:
                    log.warning("holo desk: port %s unavailable (%s)", port, e)
            if server is None:
                raise OSError("no free port for the holo desk")
            self._server = server
            self.port = server.server_address[1]
            self._stopping = False
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.5}, name="desk-http",
                         daemon=True).start()
        log.info("holo desk serving on 127.0.0.1:%d", self.port)

    def stop(self):
        """JARVIS is quitting: close open desks, then stop serving."""
        if self._server is None:
            return
        self._close_gen += 1
        deadline = time.time() + 1.0
        while self.viewers and time.time() < deadline:
            time.sleep(0.05)
        self._stopping = True
        try:
            self._server.shutdown()
            self._server.server_close()
        except Exception:
            pass
        self._server = None

    # ---------- what the app and tools call ----------
    def open(self) -> str:
        try:
            self.start()
        except OSError as e:
            return f"I couldn't start the holo desk: {e}"
        if self.viewers and self._raise():
            return "The holo desk is already up; I've brought it to the front."
        try:
            how = _launch(self.url)
        except OSError as e:
            log.warning("holo desk: couldn't open a window: %s", e)
            return f"I couldn't open the holo desk window: {e}"
        log.info("holo desk opened (%s)", how)
        return "Holo desk online."

    def close(self) -> str:
        if not self.viewers:
            return "The holo desk isn't open."
        self._close_gen += 1
        return "Holo desk closed."

    def toggle(self) -> str:
        return self.close() if self.viewers else self.open()

    def status(self) -> str:
        if not self.viewers:
            return "The holo desk is closed (say 'open the holo desk' or press Ctrl+Alt+H)."
        return f"The holo desk is open ({self.viewers} window{'s' if self.viewers > 1 else ''})."

    def note(self, who: str, text: str, tag: str):
        """Every line written to JARVIS's window also goes to the desk's conversation panel (memory only)."""
        self.transcript.append({"id": next(self._ids), "t": round(time.time(), 1), "who": who or "",
                                "text": (text or "")[:4000], "tag": tag or ""})

    def clear(self):
        self.transcript.clear()
        self.note("", "— new conversation —", "tool")

    @staticmethod
    def _raise() -> bool:
        """Bring an open desk window to the front."""
        try:
            import win32con
            import win32gui
            found = []
            win32gui.EnumWindows(lambda h, _: found.append(h) if (
                win32gui.IsWindowVisible(h) and TITLE in win32gui.GetWindowText(h)) else None, None)
            if not found:
                return False
            h = found[0]
            if win32gui.IsIconic(h):
                win32gui.ShowWindow(h, win32con.SW_RESTORE)
            win32gui.SetWindowPos(h, win32con.HWND_TOPMOST, 0, 0, 0, 0, win32con.SWP_NOMOVE | win32con.SWP_NOSIZE)
            win32gui.SetWindowPos(h, win32con.HWND_NOTOPMOST, 0, 0, 0, 0, win32con.SWP_NOMOVE | win32con.SWP_NOSIZE)
            try:
                win32gui.SetForegroundWindow(h)
            except Exception:
                pass
            return True
        except Exception:
            return False

    # ---------- live state ----------
    def _fast(self) -> dict:
        a = self.app
        if a is None:
            return {"s": "idle", "l": 0}
        state = getattr(a, "shown_state", "idle")
        level = getattr(getattr(a, "ears", None), "level", 0.0) if state == "listening" else 0.0
        return {"s": state, "l": round(float(level) * 50) / 50}

    def _jarvis(self) -> dict:
        a = self.app
        if a is None:
            return {"state": "idle", "status": "ONLINE", "modes": "", "standalone": True}
        import safety
        import voiceid
        from monitor import in_quiet_hours
        state = getattr(a, "shown_state", "idle")
        brain = getattr(a, "brain", None)
        try:
            offline = bool(brain and brain.offline())
        except Exception:
            offline = False
        try:
            modes = a._modes()
        except Exception:
            modes = ""
        cfg = getattr(a, "cfg", {})
        return {"state": state, "status": STATUS.get(state, state.upper()), "modes": modes,
                "online": bool(getattr(getattr(a, "monitor", None), "online", True)) and not offline,
                "route": (getattr(brain, "last_route", "") or (brain.routes[0].label if brain and brain.routes
                                                               else "")),
                "wake_word": bool(cfg.get("wake_word")), "speak": bool(cfg.get("speak")),
                "engine": getattr(getattr(a, "ears", None), "engine", ""), "permissions": safety.MODE,
                "voice_id": voiceid.MODE, "quiet": in_quiet_hours(),
                "asking": bool(getattr(a, "pending_confirm", None) or getattr(a, "pending_last_chance", None)),
                "queued": a.jobs.qsize() if getattr(a, "jobs", None) is not None else 0}

    def _missions(self) -> dict:
        a = self.app
        out: dict = {}
        if a is None:
            return out
        import answering
        import background
        import tools
        f = getattr(a, "focus", None)
        if f is not None and f.active:
            out["focus"] = {"ends": f.ends_at, "started": f.started, "pomodoro": f.pomodoro, "break": f.on_break}
        rec = getattr(a, "recorder", None)
        if rec is not None and rec.session is not None:
            out["recording"] = {"seconds": round(rec.session.seconds), "title": rec.session.title}
        elif rec is not None and getattr(rec, "writing", False):
            out["recording"] = {"writing": True}
        it = getattr(a, "interpreter", None)
        if it is not None and it.active:
            out["interpreter"] = list(it.pair)
        if getattr(getattr(a, "gestures", None), "enabled", False):
            out["gestures"] = True
        jobs = getattr(background, "JOBS", None)
        if jobs is not None:
            out["jobs"] = [{"id": j.id, "task": j.task[:110], "state": j.state, "started": j.started.timestamp(),
                            "finished": j.finished.timestamp() if j.finished else None} for j in list(jobs.jobs)[-5:]]
        w = getattr(a, "watchers", None)
        if w is not None:
            with w._lock:
                items = list(w.items.values())
            out["watchers"] = [{"id": x["id"], "what": x.get("what", x["kind"])[:100], "since": x["since"]}
                               for x in items[:6]]
        try:
            s = answering.state()
            out["answering"] = {"messages": s["messages"], "calls": s["calls"],
                                "on_call": bool(getattr(a, "on_call", False) or (
                                    answering.AGENT is not None and answering.AGENT.call is not None))}
        except Exception:
            pass
        guard = {}
        intruder = getattr(tools, "INTRUDER", None)
        if intruder is not None:
            guard["intruder"] = bool(getattr(intruder, "on", False))
        wb = getattr(tools, "WELLBEING", None)
        if wb is not None:
            guard["eye_breaks"] = bool(wb.eye_breaks)
            guard["posture"] = bool(wb.posture)
        out["guard"] = guard
        return out

    def _feed(self) -> list[dict]:
        a = self.app
        if a is None:
            return []
        return [{"t": round(t), "kind": k, "text": x[:140]} for t, k, x in list(getattr(a, "events_log", []))[-25:]]

    def _cached(self, name: str, every: float, fn):
        hit = self._cache.get(name)
        if hit and time.time() - hit[0] < every:
            return hit[1]
        try:
            value = fn()
        except Exception as e:
            log.info("holo desk: %s unavailable (%s)", name, type(e).__name__)
            value = hit[1] if hit else None
        self._cache[name] = (time.time(), value)
        return value

    def _slow_loop(self):
        while True:
            if not self.viewers:
                self._slow_wake.wait(60)
                self._slow_wake.clear()
                continue
            slow = {}
            for name, fn in (("deadlines", _deadlines), ("routines", lambda: _routines(self.app)),
                             ("screen", _screen_time), ("spending", _spending), ("leads", _leads)):
                try:
                    slow[name] = fn()
                except Exception as e:
                    log.info("holo desk: %s unavailable (%s)", name, type(e).__name__)
                    slow[name] = None
            slow["weather"] = self._cached("weather", WEATHER_EVERY, _weather)
            slow["calendar"] = self._cached("calendar", CALENDAR_EVERY, _calendar)
            last = (self._cache.get("markets") or (0, None))[1] or {}
            slow["markets"] = self._cached("markets", 55 if last.get("open", True) else 900, _markets)
            slow["at"] = round(time.time())
            self.slow = slow
            self.slow_version += 1
            self._slow_wake.wait(SLOW_EVERY)
            self._slow_wake.clear()

    def refresh(self):
        """Something changed (a routine added, a deadline done...): redo the slower panels now."""
        self._slow_wake.set()

    def _wake_all(self):
        self.telemetry.wake()
        if not self._slow_started:
            self._slow_started = True
            threading.Thread(target=self._slow_loop, name="desk-slow", daemon=True).start()
        self._slow_wake.set()

    def snapshot(self, since: int = 0) -> dict:
        return {"sys": self.telemetry.data, "jarvis": self._jarvis(), "missions": self._missions(),
                "feed": self._feed(), "log": [e for e in list(self.transcript) if e["id"] > since]}

    # ---------- the event stream (one per open desk) ----------
    def stream(self, h: "_Handler"):
        h.send_response(200)
        h.send_header("Content-Type", "text/event-stream; charset=utf-8")
        h._common_headers()
        h.end_headers()
        with self._lock:
            self.viewers += 1
        log.info("holo desk: a window connected (%d open)", self.viewers)
        self._wake_all()
        close_gen = self._close_gen

        def send(event: str, data) -> None:
            h.wfile.write(f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"
                          .encode("utf-8"))
            h.wfile.flush()

        try:
            h.wfile.write(b"retry: 1500\n\n")
            snap = self.snapshot(0)
            snap["slow"] = self.slow
            snap["now"] = time.time()
            send("hello", snap)
            last_id = snap["log"][-1]["id"] if snap["log"] else 0
            slow_v, last_fast, next_tick = self.slow_version, None, time.time() + 1
            while not self._stopping:
                if self._close_gen != close_gen:
                    send("close", {})
                    break
                fast = self._fast()
                if fast != last_fast:
                    send("f", fast)
                    last_fast = fast
                now = time.time()
                if now >= next_tick:
                    next_tick = now + 1
                    tick = self.snapshot(last_id)
                    if tick["log"]:
                        last_id = tick["log"][-1]["id"]
                    if self.slow_version != slow_v:
                        slow_v = self.slow_version
                        tick["slow"] = self.slow
                    tick["now"] = now
                    send("tick", tick)
                time.sleep(FAST)
        except (OSError, ValueError):
            pass  # the window closed
        except Exception:
            log.exception("holo desk: the live stream failed")
        finally:
            with self._lock:
                self.viewers -= 1
            log.info("holo desk: a window disconnected (%d open)", self.viewers)

    # ---------- what the desk asks for ----------
    def command(self, text: str) -> str:
        text = " ".join((text or "").split())[:600]
        if not text:
            return "empty"
        if self.app is None:
            self.note("YOU", text, "you")
            self.note("JARVIS", f"(stand-alone test) I'd now do: {text}", "jarvis")
            return "ok"
        self.app.ui_q.put(("ask", text))  # exactly as if it were typed into JARVIS's window
        return "ok"

    def action(self, name: str, value=None) -> str:
        a = self.app
        if name == "close":
            self._close_gen += 1
            return "ok"
        if name == "refresh":
            self.refresh()
            return "ok"
        if name == "media" and value in MEDIA:
            import tools
            threading.Thread(target=tools.media_control, args=(value,), daemon=True).start()
            return "ok"
        if name == "volume":
            try:
                pct = max(0, min(100, int(value)))
            except (TypeError, ValueError):
                return "bad value"
            import tools
            threading.Thread(target=tools.set_volume, args=(pct,), daemon=True).start()
            return "ok"
        if a is None:
            self.note("", f"  (stand-alone test) action: {name}", "tool")
            return "ok"
        events = {"talk": ("hotkey", None), "stop": ("stop", None), "wake_word": ("toggle_wake_word", None),
                  "speak": ("toggle_speak", None), "show_main": ("show", None),
                  "new_chat": ("call", getattr(a, "new_chat", None))}
        if name not in events:
            return "unknown action"
        a.ui_q.put(events[name])
        return "ok"


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False  # on Windows, reuse would let another program share the port

    def server_bind(self):
        try:  # nobody else may bind this port while JARVIS has it
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        except (AttributeError, OSError):
            pass
        super().server_bind()


class _Handler(BaseHTTPRequestHandler):
    desk: HoloDesk = None  # type: ignore[assignment]  (set per server)
    server_version = "JARVIS"
    sys_version = ""

    def log_message(self, fmt, *args):  # no access log
        pass

    def _common_headers(self):
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")

    def _send(self, code: int, body: bytes, ctype: str = "text/plain; charset=utf-8", extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self._common_headers()
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").strip().lower()
        return host in (f"127.0.0.1:{self.desk.port}", f"localhost:{self.desk.port}")

    def _key_ok(self, given: str) -> bool:
        return bool(given) and hmac.compare_digest(given.encode(), self.desk.key.encode())

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, b"Forbidden")
        url = urlparse(self.path)
        if not self._key_ok((parse_qs(url.query).get("k") or [""])[0]):
            return self._send(403, b"Forbidden: open the holo desk from JARVIS.")
        if url.path == "/":
            try:
                html = PAGE.read_text(encoding="utf-8")
            except OSError:
                return self._send(500, b"holodesk.html is missing")
            nonce = secrets.token_urlsafe(16)
            html = html.replace("__DESK_KEY__", self.desk.key).replace("__NONCE__", nonce)
            csp = (f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; connect-src 'self'; "
                   "img-src 'self' data:; font-src 'self' data:; base-uri 'none'; form-action 'none'; "
                   "frame-ancestors 'none'")
            return self._send(200, html.encode("utf-8"), "text/html; charset=utf-8",
                              {"Content-Security-Policy": csp})
        if url.path == "/api/stream":
            return self.desk.stream(self)
        if url.path == "/api/state":
            snap = self.desk.snapshot(0)
            snap["slow"] = self.desk.slow
            return self._send(200, json.dumps(snap, default=str).encode("utf-8"), "application/json")
        return self._send(404, b"Not found")

    def do_POST(self):
        if not self._host_ok() or not self._key_ok(self.headers.get("X-Desk-Key", "")):
            return self._send(403, b"Forbidden")
        origin = self.headers.get("Origin")
        if origin and origin not in (f"http://127.0.0.1:{self.desk.port}", f"http://localhost:{self.desk.port}"):
            return self._send(403, b"Forbidden")
        if not (self.headers.get("Content-Type") or "").startswith("application/json"):
            return self._send(415, b"JSON only")
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if not 0 < length <= 4096:
            return self._send(413, b"Too large")
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return self._send(400, b"Bad JSON")
        path = urlparse(self.path).path
        if path == "/api/cmd":
            result = self.desk.command(str(body.get("text") or ""))
        elif path == "/api/action":
            result = self.desk.action(str(body.get("action") or ""), body.get("value"))
        else:
            return self._send(404, b"Not found")
        return self._send(200, json.dumps({"result": result}).encode("utf-8"), "application/json")

    def do_OPTIONS(self):  # no cross-origin requests, ever
        self._send(405, b"Not allowed")


if __name__ == "__main__":  # stand-alone preview with live telemetry and no JARVIS: python holodesk.py
    desk = HoloDesk(port=int(env("JARVIS_DESK_PORT", "47655") or 47655))
    desk.note("JARVIS", "Stand-alone preview: telemetry is live, commands are only echoed.", "jarvis")
    print(desk.open(), desk.url)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        desk.stop()
