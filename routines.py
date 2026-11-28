"""Routines: reminders and recurring tasks that survive restarts.

Each routine is either
  - a "reminder": JARVIS just says the text at that time, or
  - a "task": JARVIS carries out the text as an instruction at that time (e.g. "brief me on weather and news").
Schedules: once (at a date/time or in N minutes), daily at HH:MM on chosen days, or every N minutes.
"""
from __future__ import annotations

import datetime as _dt
import threading
from typing import Callable

from settings import DATA, log, read_json, write_json

ROUTINES_FILE = DATA / "routines.json"
DAY_NAMES = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
CATCH_UP = _dt.timedelta(minutes=90)  # a recurring routine missed by less than this (PC asleep/off) still runs


def parse_days(days) -> list[int]:
    if days is None or days == [] or days == "":
        return list(range(7))
    if isinstance(days, str):
        key = days.strip().lower()
        if key in ("daily", "every day", "everyday", "all"):
            return list(range(7))
        if key in ("weekdays", "weekday", "workdays"):
            return [0, 1, 2, 3, 4]
        if key in ("weekends", "weekend"):
            return [5, 6]
        days = [d for d in key.replace(",", " ").split() if d]
    out = []
    for d in days:
        if isinstance(d, int) and 0 <= d <= 6:
            out.append(d)
            continue
        name = str(d).strip().lower()[:3]
        if name not in DAY_NAMES:
            raise ValueError(f"Unknown day '{d}'. Use mon..sun, 'weekdays' or 'weekends'.")
        out.append(DAY_NAMES.index(name))
    return sorted(set(out))


def parse_hhmm(value: str) -> tuple[int, int]:
    value = value.strip().lower().replace(".", ":")
    pm, am = value.endswith("pm"), value.endswith("am")
    value = value.removesuffix("pm").removesuffix("am").strip()
    hh, _, mm = value.partition(":")
    h, m = int(hh), int(mm or 0)
    if pm and h < 12:
        h += 12
    if am and h == 12:
        h = 0
    if not (0 <= h < 24 and 0 <= m < 60):
        raise ValueError(f"Bad time '{value}'. Use HH:MM (24-hour).")
    return h, m


def parse_at(value: str, now: _dt.datetime) -> _dt.datetime:
    value = value.strip()
    try:
        return _dt.datetime.fromisoformat(value.replace(" ", "T", 1) if len(value) > 8 else value)
    except ValueError:
        pass
    h, m = parse_hhmm(value)  # bare time: today, or tomorrow if already passed
    at = now.replace(hour=h, minute=m, second=0, microsecond=0)
    return at if at > now else at + _dt.timedelta(days=1)


def next_run(sched: dict, after: _dt.datetime) -> _dt.datetime | None:
    kind = sched["type"]
    if kind == "once":
        at = _dt.datetime.fromisoformat(sched["at"])
        return at if at > after else None
    if kind == "daily":
        h, m = parse_hhmm(sched["time"])
        days = sched.get("days") or list(range(7))
        for i in range(8):
            day = (after + _dt.timedelta(days=i)).date()
            cand = _dt.datetime.combine(day, _dt.time(h, m))
            if cand > after and cand.weekday() in days:
                return cand
        return None
    if kind == "interval":
        start = _dt.datetime.fromisoformat(sched["start"])
        step = _dt.timedelta(minutes=sched["minutes"])
        if start > after:
            return start
        n = int((after - start) / step) + 1
        return start + n * step
    raise ValueError(f"Unknown schedule type {kind}")


def describe_schedule(sched: dict) -> str:
    if sched["type"] == "once":
        return "once at " + _dt.datetime.fromisoformat(sched["at"]).strftime("%a %d %b %I:%M %p")
    if sched["type"] == "daily":
        days = sched.get("days") or list(range(7))
        if len(days) == 7:
            when = "every day"
        elif days == [0, 1, 2, 3, 4]:
            when = "weekdays"
        elif days == [5, 6]:
            when = "weekends"
        else:
            when = ", ".join(DAY_NAMES[d].title() for d in days)
        h, m = parse_hhmm(sched["time"])
        return f"{when} at {_dt.time(h, m).strftime('%I:%M %p')}"
    return f"every {sched['minutes']:g} minutes"


class Routines:
    def __init__(self, on_fire: Callable[[dict, int], None] = lambda r, late: None, path=ROUTINES_FILE):
        self.path = path
        self.on_fire = on_fire  # (routine, minutes_late)
        self.lock = threading.RLock()
        data = read_json(path, {})
        self.items: list[dict] = data.get("routines", [])
        self.next_id: int = data.get("next_id", max([r["id"] for r in self.items], default=0) + 1)
        self._stop = threading.Event()

    # ---------- persistence ----------
    def _save(self):
        write_json(self.path, {"routines": self.items, "next_id": self.next_id})

    # ---------- public API (used by the tools) ----------
    def add(self, text: str, kind: str = "reminder", at: str | None = None, in_minutes: float | None = None,
            daily_time: str | None = None, days=None, every_minutes: float | None = None,
            now: _dt.datetime | None = None) -> dict:
        now = now or _dt.datetime.now()
        text = " ".join((text or "").split())
        if not text:
            raise ValueError("A routine needs some text: what to say or what to do.")
        if kind not in ("reminder", "task"):
            raise ValueError("kind must be 'reminder' (just say it) or 'task' (do it).")
        given = [x is not None and x != "" for x in (at, in_minutes, daily_time, every_minutes)]
        if sum(given) != 1:
            raise ValueError("Give exactly one of: at, in_minutes, daily_time, every_minutes.")
        if at:
            sched = {"type": "once", "at": parse_at(at, now).isoformat(timespec="minutes")}
        elif in_minutes is not None:
            if float(in_minutes) <= 0:
                raise ValueError("in_minutes must be positive.")
            sched = {"type": "once", "at": (now + _dt.timedelta(minutes=float(in_minutes))).isoformat(timespec="seconds")}
        elif daily_time:
            h, m = parse_hhmm(daily_time)
            sched = {"type": "daily", "time": f"{h:02d}:{m:02d}", "days": parse_days(days)}
        else:
            minutes = float(every_minutes)
            if minutes < 1:
                raise ValueError("every_minutes must be at least 1.")
            sched = {"type": "interval", "minutes": minutes,
                     "start": (now + _dt.timedelta(minutes=minutes)).isoformat(timespec="seconds")}
        nxt = next_run(sched, now)
        if nxt is None:
            raise ValueError("That time is already in the past.")
        with self.lock:
            routine = {"id": self.next_id, "kind": kind, "text": text, "schedule": sched,
                       "next": nxt.isoformat(timespec="seconds"), "created": now.isoformat(timespec="seconds")}
            self.items.append(routine)
            self.next_id += 1
            self._save()
        log.info("routine added %s", routine)
        return routine

    def remove(self, routine_id: int) -> str:
        with self.lock:
            for r in self.items:
                if r["id"] == int(routine_id):
                    self.items.remove(r)
                    self._save()
                    return f"Cancelled routine #{r['id']}: {r['text']}"
        return f"No routine #{routine_id}."

    def describe(self, r: dict) -> str:
        nxt = _dt.datetime.fromisoformat(r["next"]).strftime("%a %d %b %I:%M %p") if r.get("next") else "never"
        return f"#{r['id']} [{r['kind']}] \"{r['text']}\" — {describe_schedule(r['schedule'])} (next: {nxt})"

    def list_text(self) -> str:
        with self.lock:
            if not self.items:
                return "No routines or reminders are scheduled."
            return "\n".join(self.describe(r) for r in sorted(self.items, key=lambda r: r["next"]))

    # ---------- engine ----------
    def due(self, now: _dt.datetime) -> list[tuple[dict, int]]:
        """Pop everything that should fire at `now`, rescheduling recurring ones. Returns (routine, minutes_late)."""
        fired, changed = [], False
        with self.lock:
            for r in list(self.items):
                when = _dt.datetime.fromisoformat(r["next"])
                if when > now:
                    continue
                changed = True
                late = now - when
                if r["schedule"]["type"] == "once":
                    self.items.remove(r)
                    fired.append((r, int(late.total_seconds() // 60)))
                    continue
                if late <= CATCH_UP:
                    fired.append((dict(r), int(late.total_seconds() // 60)))
                nxt = next_run(r["schedule"], now)
                r["next"] = nxt.isoformat(timespec="seconds") if nxt else None
                r["last"] = now.isoformat(timespec="seconds")
                if nxt is None:
                    self.items.remove(r)
            if changed:
                self._save()
        return fired

    def start(self):
        threading.Thread(target=self._loop, name="routines", daemon=True).start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        while not self._stop.is_set():
            try:
                for routine, late in self.due(_dt.datetime.now()):
                    log.info("routine fired #%s (%s min late)", routine["id"], late)
                    self.on_fire(routine, late)
            except Exception:
                log.exception("routine loop error")
            self._stop.wait(5 if self._soon() else 15)

    def _soon(self) -> bool:
        with self.lock:
            soon = _dt.datetime.now() + _dt.timedelta(seconds=20)
            return any(r.get("next") and _dt.datetime.fromisoformat(r["next"]) <= soon for r in self.items)
