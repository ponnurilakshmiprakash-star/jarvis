"""Deadline tracker: assignments, exams, submissions, fees and other due dates, found in your email, calendar and
lecture notes, or added by you, with reminders 3 days before, the day before and on the day.

Scanning happens when you ask ("check my email for deadlines"), or once a day if you turn that on ("scan my email
for deadlines every day"). A scan reads the subject and first lines of recent emails that mention deadlines, exams,
fees and so on (read-only), plus calendar events and recorded lectures' to-do lists, and asks the AI to pick out the
due dates. Only the deadlines are kept, in data/deadlines.json.
"""
from __future__ import annotations

import datetime as _dt
import json
import re
import threading
from typing import Callable

from settings import DATA, log, read_json, write_json

FILE = DATA / "deadlines.json"
SCAN_DAYS = 21
EMAIL_QUERY = (f"newer_than:{SCAN_DAYS}d (deadline OR due OR submit OR submission OR assignment OR homework OR exam "
               "OR test OR quiz OR viva OR \"last date\" OR registration OR fee OR fees OR payment OR renewal OR expires "
               "OR expiry OR interview OR apply)")
CAL_WORDS = re.compile(r"deadline|due|submi|assignment|homework|exam|test|quiz|viva|last date|registration|fee|"
                       r"payment|renewal|expir|interview|project|review", re.I)
PROMPT = """Today is {today}. From the material below, list every upcoming deadline or due date the owner must act on: assignment, homework, project or form submissions, exams, tests and vivas, registrations, applications, fee or bill payments, renewals and expiries, interviews. Ignore past dates, marketing and sales offers, newsletters, and announcements that need no action. Work out relative dates ("next Friday", "tomorrow") from the date of the email or recording.
Reply with JSON only: a list of {{"title": "what is due, short", "due": "YYYY-MM-DD" or "YYYY-MM-DD HH:MM", "source": "email" | "calendar" | "lecture", "from": "the sender's name, calendar or lecture title"}}. Reply [] if there are none.

{material}"""


_FILLER = {"submit", "submission", "the", "a", "an", "of", "for", "on", "to", "due", "deadline", "pay", "payment",
            "and", "your", "my"}


def _now() -> _dt.datetime:
    return _dt.datetime.now()


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _parse_due(text: str) -> _dt.datetime | None:
    text = (text or "").strip()
    if not text:
        return None
    low = text.lower()
    today = _now().replace(hour=0, minute=0, second=0, microsecond=0)
    if low in ("today", "tonight"):
        return today
    if low == "tomorrow":
        return today + _dt.timedelta(days=1)
    m = re.fullmatch(r"in (\d+) (day|week)s?", low)
    if m:
        return today + _dt.timedelta(days=int(m.group(1)) * (7 if m.group(2) == "week" else 1))
    try:
        return _dt.datetime.fromisoformat(text)
    except ValueError:
        pass
    try:
        from dateutil import parser
        d = parser.parse(text, default=today, dayfirst=True, fuzzy=True)
        if d < today and not re.search(r"\d{4}", text):  # "5 March" already passed this year: next year
            d = d.replace(year=d.year + 1)
        return d
    except (ValueError, OverflowError):
        return None


def _when(due: _dt.datetime, has_time: bool) -> str:
    days = (due.date() - _now().date()).days
    rel = ("today" if days == 0 else "tomorrow" if days == 1 else f"in {days} days" if 1 < days < 14
           else f"{-days} day{'s' * (days != -1)} ago" if days < 0 else "")
    date = due.strftime("%a %d %b" + (" %I:%M %p" if has_time else ""))
    return f"{date} ({rel})" if rel else date


class Deadlines:
    def __init__(self, say: Callable[[str], None] | None = None):
        self.say = say or (lambda t: log.info("deadlines: %s", t))
        self._lock = threading.Lock()
        self._stop = threading.Event()

    # ----- storage -----
    def _load(self) -> dict:
        data = read_json(FILE, {})
        data.setdefault("items", [])
        data.setdefault("next_id", 1)
        data.setdefault("auto_scan", False)
        return data

    def _save(self, data: dict):
        write_json(FILE, data)

    def _add(self, data: dict, title: str, due: _dt.datetime, has_time: bool, source: str, origin: str) -> bool:
        words = set(_norm(title).split()) - _FILLER
        for it in data["items"]:
            if it["due"][:10] != due.date().isoformat():
                continue
            other = set(_norm(it["title"]).split()) - _FILLER
            if words == other or (words and other and len(words & other) / len(words | other) >= 0.5):
                return False  # the same deadline, worded differently
        data["items"].append({"id": data["next_id"], "title": title.strip()[:150],
                              "due": due.isoformat(timespec="minutes"), "has_time": has_time, "source": source,
                              "from": origin[:80], "done": False, "reminded": [],
                              "added": _now().isoformat(timespec="seconds")})
        data["next_id"] += 1
        return True

    # ----- scanning -----
    def _material(self) -> tuple[str, list[str]]:
        import mail_calendar
        parts, used = [], []
        try:
            if mail_calendar._gmail():
                mails = mail_calendar.check_email(False, 25, EMAIL_QUERY)
            else:
                mails = mail_calendar.check_email(False, 25, "")
            if mails and not mails.startswith("No "):
                parts.append("EMAILS:\n" + mails)
                used.append("email")
        except Exception as e:
            log.info("deadlines: email not available (%s)", type(e).__name__)
        try:
            now = _now().astimezone()
            evs = [e for e in mail_calendar.events(now, now + _dt.timedelta(days=60)) if CAL_WORDS.search(e["title"])]
            if evs:
                parts.append("CALENDAR EVENTS:\n" + "\n".join(
                    f"- {e['start']:%Y-%m-%d %H:%M}{' (all day)' if e['all_day'] else ''}: {e['title']}" for e in evs))
                used.append("calendar")
        except Exception as e:
            log.info("deadlines: calendar not available (%s)", type(e).__name__)
        try:
            import recorder
            cutoff = (_now() - _dt.timedelta(days=SCAN_DAYS)).isoformat()
            for e in [e for e in recorder._index() if e.get("started", "") >= cutoff][-6:]:
                from pathlib import Path
                notes = Path(e["notes"]).read_text(encoding="utf-8") if Path(e["notes"]).exists() else ""
                m = re.search(r"## To-dos and deadlines\s*\n(.*?)(?:\n## |\Z)", notes, re.S)
                if m and "none mentioned" not in m.group(1).lower():
                    parts.append(f"LECTURE \"{e['title']}\" recorded {e['started'][:10]}:\n{m.group(1).strip()}")
                    if "lecture" not in used:
                        used.append("lecture")
        except Exception as e:
            log.info("deadlines: recordings not available (%s)", type(e).__name__)
        return "\n\n".join(parts), used

    def scan(self, quiet: bool = False) -> str:
        import brain
        material, used = self._material()
        if not material:
            return ("Nothing to scan: email and calendar aren't connected (say 'connect my Gmail') and there are no "
                    "recent lecture recordings. Deadlines can also be added by telling me.")
        try:
            reply = brain.complete(PROMPT.format(today=_now().strftime("%A %d %B %Y"), material=material[:60000]),
                                   max_tokens=2500, timeout=120)
        except Exception as e:
            return f"Couldn't check for deadlines (no AI model answered: {type(e).__name__})."
        m = re.search(r"\[.*\]", reply, re.S)
        try:
            found = json.loads(m.group(0)) if m else []
        except ValueError:
            found = []
        new = []
        with self._lock:
            data = self._load()
            for f in found if isinstance(found, list) else []:
                if not isinstance(f, dict) or not f.get("title"):
                    continue
                due = _parse_due(str(f.get("due", "")))
                if not due or due.date() < _now().date():
                    continue
                has_time = bool(re.search(r"\d{1,2}:\d{2}", str(f.get("due", ""))))
                if self._add(data, str(f["title"]), due, has_time, str(f.get("source", "email")),
                             str(f.get("from", ""))):
                    new.append(data["items"][-1])
            data["last_scan"] = _now().date().isoformat()
            self._save(data)
        log.info("deadlines: scanned %s, %d found, %d new", "+".join(used), len(found), len(new))
        if quiet:
            return self._describe(new) if new else ""
        head = f"Checked your {', '.join(used)}: "
        if not new:
            return head + "no new deadlines. " + self.list_upcoming()
        return head + f"{len(new)} new deadline{'s' * (len(new) > 1)}.\n" + self.list_upcoming()

    @staticmethod
    def _describe(items: list[dict]) -> str:
        return "; ".join(f"{it['title']}, due {_when(_dt.datetime.fromisoformat(it['due']), it['has_time'])}"
                         for it in items)

    # ----- listing & editing -----
    def list_upcoming(self, include_done: bool = False) -> str:
        data = self._load()
        today = _now().date()
        items = [it for it in data["items"] if include_done or not it["done"]]
        items = [it for it in items if _dt.datetime.fromisoformat(it["due"]).date() >= today - _dt.timedelta(days=7)]
        if not items:
            return "No upcoming deadlines."
        items.sort(key=lambda it: it["due"])
        rows = []
        for it in items[:25]:
            due = _dt.datetime.fromisoformat(it["due"])
            status = " ✓ done" if it["done"] else " ⚠ OVERDUE" if due.date() < today else ""
            src = f" [{it['source']}{': ' + it['from'] if it.get('from') else ''}]" if it.get("source") else ""
            rows.append(f"#{it['id']} {it['title']}: {_when(due, it['has_time'])}{status}{src}")
        return "Deadlines:\n" + "\n".join(rows)

    def add(self, title: str, due: str) -> str:
        when = _parse_due(due)
        if not title or not when:
            return "Give the deadline's title and its date (YYYY-MM-DD, optionally HH:MM)."
        with self._lock:
            data = self._load()
            ok = self._add(data, title, when, bool(re.search(r"\d{1,2}:\d{2}", due)), "added by you", "")
            self._save(data)
        return (f"Added: {title}, due {_when(when, bool(re.search(r'[0-9]:[0-9]', due)))}. I'll remind them 3 days "
                "before, the day before and on the day." if ok else "That deadline is already on the list.")

    def _find(self, data: dict, which: str) -> dict | None:
        w = (which or "").strip().lstrip("#")
        if w.isdigit():
            return next((it for it in data["items"] if it["id"] == int(w)), None)
        words = _norm(w).split()
        hits = [it for it in data["items"] if words and all(x in _norm(it["title"]) for x in words)]
        return hits[0] if hits else None

    def mark_done(self, which: str) -> str:
        with self._lock:
            data = self._load()
            it = self._find(data, which)
            if not it:
                return f"No deadline matches '{which}'. " + self.list_upcoming()
            it["done"] = True
            self._save(data)
        return f"Marked done: {it['title']}. No more reminders for it."

    def remove(self, which: str) -> str:
        with self._lock:
            data = self._load()
            it = self._find(data, which)
            if not it:
                return f"No deadline matches '{which}'."
            data["items"].remove(it)
            self._save(data)
        return f"Removed: {it['title']}."

    def set_auto(self, on: bool) -> str:
        with self._lock:
            data = self._load()
            data["auto_scan"] = on
            self._save(data)
        if on:
            return ("Daily deadline check on: each morning I'll look through new emails that mention deadlines, exams "
                    "or fees (subject and first lines, read-only), the calendar and lecture notes, and tell them about "
                    "new deadlines.")
        return "Daily deadline check off. I'll still remind them about the deadlines already on the list."

    # ----- reminders -----
    def start(self):
        threading.Thread(target=self._loop, name="deadlines", daemon=True).start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        while not self._stop.wait(600):
            try:
                self._tick()
            except Exception:
                log.exception("deadline reminders failed")

    def _tick(self):
        from monitor import in_quiet_hours
        now = _now()
        if now.hour < 8 or in_quiet_hours():
            return
        data = self._load()
        if data.get("auto_scan") and data.get("last_scan") != now.date().isoformat():
            found = self.scan(quiet=True)
            if found:
                self.say(f"I found new deadlines in your email: {found}.")
            data = self._load()
        due_soon = []
        with self._lock:
            data = self._load()
            for it in data["items"]:
                if it["done"]:
                    continue
                days = (_dt.datetime.fromisoformat(it["due"]).date() - now.date()).days
                mark = {0: "0d", 1: "1d", 3: "3d"}.get(days) if days in (0, 1, 3) else (
                    "2d" if days == 2 and "3d" not in it["reminded"] else None)
                if mark and mark not in it["reminded"]:
                    it["reminded"].append(mark)
                    due_soon.append(it)
            if due_soon:
                self._save(data)
        if due_soon:
            self.say("Deadline reminder: " + self._describe(due_soon) + ".")


DEADLINES = Deadlines()
