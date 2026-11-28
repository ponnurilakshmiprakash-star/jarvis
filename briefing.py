"""JARVIS speaking first: the morning briefing and the "you've been at it a while" nudge.

- Morning briefing: the first time you use the laptop each morning (5 am to noon), JARVIS greets you with the
  weather, your first calendar event, deadlines due today or tomorrow and, if it's low, the battery. Once a day.
  "Brief me" gives it at any time. Built on the laptop from data JARVIS already has (no AI call); the weather comes
  from Open-Meteo for JARVIS_CITY or the city JARVIS remembers you live in.
- Session nudge: after two hours of use without a five-minute break, one quiet suggestion to stretch (not during
  focus mode, a recording or the interpreter).
Battery, overheating and disk warnings are in monitor.py; the welcome-back summary is in presence.py / jarvis.py.
"""
from __future__ import annotations

import datetime as _dt
import re
import threading
import time
from typing import Callable

import settings
from settings import DATA, env, log, read_json, write_json

FILE = DATA / "proactive.json"
SESSION_MINUTES = int(env("JARVIS_SESSION_NUDGE_MINUTES", "120") or 120)
BREAK_SECONDS = 300  # idle this long counts as a break
MORNING = (5, 12)


def _now() -> _dt.datetime:
    return _dt.datetime.now()


def _sir(sentence_start: bool = False) -> str:
    a = settings.ADDRESS
    return f", {a}" if a and not sentence_start else (a.capitalize() if a else "")


def _city() -> str:
    city = env("JARVIS_CITY", "")
    if city:
        return city
    try:
        import tools
        if tools.MEMORY is not None:
            facts = tools.MEMORY.facts
        else:  # run outside JARVIS (e.g. python cloud.py setup): read the saved memory
            import memory
            facts = memory.Memory().facts
        text = " ".join(f["text"] for f in facts)
        m = re.search(r"\b(?:(?:live|living|based|stay(?:ing)?|reside|located)s?\s+in|(?:home\s*town|home city|city)"
                      r"\s+is)\s+([A-Z][\w .'-]{1,40}?)(?:[.,;]|\s+(?:and|with|since|for)\b|$)", text)
        return m.group(1).strip() if m else ""
    except Exception:
        return ""


def weather_line() -> str:
    city = _city()
    if not city:
        return ""
    try:
        import tools
        w = tools.get_weather(city)
        now = re.search(r"Now: ([^,]+), ([\d.-]+)°C", w)
        today = re.search(r"Today: [^,]+, ([\d.-]+)–([\d.-]+)°C, rain chance (\d+)%", w)
        if not now:
            return ""
        out = f"It's {round(float(now.group(2)))} degrees and {now.group(1).lower()} outside"
        if today:
            out += f", with a high of {round(float(today.group(2)))}"
            rain = int(today.group(3))
            if rain >= 50:
                out += f" and a {rain} percent chance of rain, so an umbrella might be wise"
            elif rain >= 25:
                out += f" and a {rain} percent chance of rain"
        return out + "."
    except Exception as e:
        log.info("briefing: weather unavailable (%s)", type(e).__name__)
        return ""


def calendar_line(now: _dt.datetime) -> str:
    try:
        import google_account
        import mail_calendar
        if not (google_account.connected() or mail_calendar._calendars()):
            return ""
        start = now.astimezone()
        end = start.replace(hour=23, minute=59, second=59)
        evs = [e for e in mail_calendar.events(start, end) if not e.get("all_day")]
        if not evs:
            return "Your calendar is clear today."
        first = evs[0]
        when = first["start"].strftime("%I:%M %p").lstrip("0").replace(":00 ", " ")
        more = f" and {len(evs) - 1} more after that" if len(evs) > 1 else ""
        return f"First on the calendar: {first['title']} at {when}{more}."
    except Exception as e:
        log.info("briefing: calendar unavailable (%s)", type(e).__name__)
        return ""


def deadline_line(now: _dt.datetime) -> str:
    try:
        import deadlines
        data = read_json(deadlines.FILE, {"items": []})
        soon = []
        for it in data.get("items", []):
            if it.get("done"):
                continue
            days = (_dt.datetime.fromisoformat(it["due"]).date() - now.date()).days
            if 0 <= days <= 1:
                soon.append((days, it["title"]))
        if not soon:
            return ""
        soon.sort()
        parts = [f"{t} is due {'today' if d == 0 else 'tomorrow'}" for d, t in soon[:3]]
        extra = f", plus {len(soon) - 3} more" if len(soon) > 3 else ""
        return "A reminder: " + "; ".join(parts) + extra + "."
    except Exception as e:
        log.info("briefing: deadlines unavailable (%s)", type(e).__name__)
        return ""


def battery_line() -> str:
    try:
        import psutil
        b = psutil.sensors_battery()
        if b and not b.power_plugged and b.percent < 30:
            return f"The battery is at {int(b.percent)} percent; you may want the charger nearby."
    except Exception:
        pass
    return ""


def compose(now: _dt.datetime | None = None) -> str:
    now = now or _now()
    part = "morning" if now.hour < 12 else "afternoon" if now.hour < 17 else "evening"
    lines = [f"Good {part}{_sir()}.", f"It's {now.strftime('%A')}, {now.strftime('%I:%M %p').lstrip('0')}."]
    for line in (weather_line(), calendar_line(now), deadline_line(now), battery_line()):
        if line:
            lines.append(line)
    if len(lines) == 2:
        lines.append("Nothing pressing on the schedule.")
    return " ".join(lines)


class Proactive:
    def __init__(self, say: Callable[[str], None], idle_seconds: Callable[[], float],
                 locked: Callable[[], bool] = lambda: False, busy: Callable[[], bool] = lambda: False):
        self.say, self.idle_seconds, self.locked, self.busy = say, idle_seconds, locked, busy
        st = read_json(FILE, {})
        self.briefing_on = st.get("briefing", True)
        self.nudge_on = st.get("nudge", True)
        self.last_brief = st.get("last_brief", "")
        self._session_start: float | None = None
        self._nudged = False
        self._stop = threading.Event()

    def _save(self):
        write_json(FILE, {"briefing": self.briefing_on, "nudge": self.nudge_on, "last_brief": self.last_brief})

    def start(self):
        threading.Thread(target=self._run, name="proactive", daemon=True).start()

    def stop(self):
        self._stop.set()

    def set(self, which: str, on: bool) -> str:
        if which in ("briefing", "all"):
            self.briefing_on = on
        if which in ("nudge", "session", "all"):
            self.nudge_on = on
        self._save()
        return self.status()

    def status(self) -> str:
        return (f"Morning briefing {'on' if self.briefing_on else 'off'}; break nudge after {SESSION_MINUTES} minutes "
                f"{'on' if self.nudge_on else 'off'}.")

    def _run(self):
        while not self._stop.wait(20):
            try:
                self.tick()
            except Exception:
                log.exception("proactive tick failed")

    def due(self, now: _dt.datetime | None = None) -> bool:
        now = now or _now()
        return (self.briefing_on and self.last_brief != now.date().isoformat()
                and MORNING[0] <= now.hour < MORNING[1])

    def mark_done(self, now: _dt.datetime | None = None):
        self.last_brief = (now or _now()).date().isoformat()
        self._save()

    def tick(self, now: _dt.datetime | None = None):
        now = now or _now()
        idle = self.idle_seconds()
        locked = self.locked()
        active = idle < 60 and not locked
        # morning briefing: first activity of the morning
        today = now.date().isoformat()
        if (self.briefing_on and active and self.last_brief != today and MORNING[0] <= now.hour < MORNING[1]
                and not self.busy()):
            self.last_brief = today
            self._save()
            text = compose(now)
            log.info("morning briefing (%d chars)", len(text))
            self.say(text)
        # session nudge
        if idle >= BREAK_SECONDS or locked:
            self._session_start, self._nudged = None, False
        elif active:
            if self._session_start is None:
                self._session_start = time.time() - idle
            elif (self.nudge_on and not self._nudged and not self.busy()
                  and time.time() - self._session_start >= SESSION_MINUTES * 60):
                self._nudged = True
                hours = (time.time() - self._session_start) / 3600
                span = "two hours" if hours < 2.5 else f"about {round(hours)} hours"
                self.say(f"You've been at it for {span}{_sir()}. Might be a good moment to stretch your legs.")
