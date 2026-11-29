"""Email and calendar, read-only, for briefings and questions.

Google (recommended): say "connect my Google account" and sign in in the browser (google_account.py). JARVIS then
reads Gmail and Google Calendar through Google's API with read-only permission.

Or, without the Google sign-in:
Email by IMAP: works with Gmail and most providers. For Gmail, turn on 2-Step Verification, then create an app
password at https://myaccount.google.com/apppasswords and put it in .env:
    EMAIL_ADDRESS=you@gmail.com
    EMAIL_APP_PASSWORD=abcd efgh ijkl mnop
    # EMAIL_IMAP_HOST=imap.gmail.com   (default; e.g. outlook.office365.com, imap.mail.yahoo.com)
JARVIS only reads: it never sends, deletes or marks mail as read.

Calendar: in Google Calendar, Settings > (your calendar) > Integrate calendar > "Secret address in iCal format".
Put it in .env as CALENDAR_ICS_URL=... (comma-separate several). Outlook calendars can publish an .ics link too.
JARVIS_CALENDAR_ALERTS=10 says "<event> starts in 10 minutes" before each event (0 = off).
"""
from __future__ import annotations

import datetime as _dt
import email
import email.header
import email.utils
import html
import base64
import imaplib
import re
import threading
import time
import urllib.parse
import urllib.request
from typing import Callable

import google_account as google

from settings import env, log

EMAIL = env("EMAIL_ADDRESS")
PASSWORD = env("EMAIL_APP_PASSWORD").replace(" ", "")
IMAP_HOST = env("EMAIL_IMAP_HOST", "imap.gmail.com")
ICS_URLS = [u.strip() for u in env("CALENDAR_ICS_URL").split(",") if u.strip()]
ALERT_MINUTES = float(env("JARVIS_CALENDAR_ALERTS", "10") or 0)


# ---------------------------------------------------------------------------- email
def _decode(value: str | None) -> str:
    if not value:
        return ""
    parts = []
    for text, charset in email.header.decode_header(value):
        if isinstance(text, bytes):
            try:
                text = text.decode(charset or "utf-8", errors="replace")
            except LookupError:
                text = text.decode("utf-8", errors="replace")
        parts.append(text)
    return " ".join("".join(parts).split())


def _body(msg: email.message.Message) -> str:
    """The readable text of an email (plain text preferred, else HTML stripped)."""
    plain, rich = [], []
    for part in msg.walk() if msg.is_multipart() else [msg]:
        if part.get_content_maintype() != "text" or part.get("Content-Disposition", "").startswith("attachment"):
            continue
        try:
            text = part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", errors="replace")
        except Exception:
            continue
        (plain if part.get_content_subtype() == "plain" else rich).append(text)
    if plain:
        text = "\n".join(plain)
    else:
        text = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", "\n".join(rich))
        text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def _connect() -> imaplib.IMAP4_SSL:
    if not (EMAIL and PASSWORD):
        raise RuntimeError("Email isn't set up: say 'connect my Google account' (see README), or add "
                           "EMAIL_ADDRESS and EMAIL_APP_PASSWORD to .env.")
    box = imaplib.IMAP4_SSL(IMAP_HOST, timeout=20)
    try:
        box.login(EMAIL, PASSWORD)
    except imaplib.IMAP4.error as e:
        raise RuntimeError("The email login was refused: check EMAIL_ADDRESS and the app password in .env "
                           f"({e}).") from None
    box.select("INBOX", readonly=True)  # read-only: nothing gets marked as read
    return box


def _gmail() -> bool:
    return google.has(google.GMAIL_SCOPE)


def _gmail_check(unread_only: bool, limit: int, search: str) -> str:
    # No search: the inbox. With a search: all mail (Gmail's own search syntax works: from:, subject:, older_than:...)
    q = " ".join(x for x in ("" if search.strip() else "in:inbox", "is:unread" if unread_only else "", search.strip())
                 if x)
    r = google.api(f"{google.GMAIL_API}/messages", q=q, maxResults=max(1, min(int(limit), 25)))
    ids = [m["id"] for m in r.get("messages", [])]
    if not ids:
        return "No unread emails." if unread_only and not search else "No matching emails."
    out = []
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=8) as pool:  # one request per email: fetch them side by side
        metas = list(pool.map(lambda mid: google.api(f"{google.GMAIL_API}/messages/{mid}", format="metadata",
                                                     metadataHeaders=["From", "Subject", "Date"]), ids))
    for mid, m in zip(ids, metas):
        headers = {h["name"].lower(): h["value"] for h in (m.get("payload") or {}).get("headers", [])}
        name, addr = email.utils.parseaddr(_decode(headers.get("from")))
        when = _dt.datetime.fromtimestamp(int(m.get("internalDate", 0)) / 1000).astimezone()
        snippet = " ".join(html.unescape(m.get("snippet", "")).split())[:160]
        out.append(f"#{mid} | {when:%a %d %b %I:%M %p} | from {name or addr} | "
                   f"{_decode(headers.get('subject')) or '(no subject)'} | {snippet}")
    total = r.get("resultSizeEstimate", len(ids))
    head = (f"{'About ' if total > len(ids) else ''}{max(total, len(ids))} {'unread ' if unread_only else ''}email(s)"
            + (f" matching '{search}'" if search else ""))
    return head + ", newest first (id | date | sender | subject | start of text):\n" + "\n".join(out)


def check_email(unread_only: bool = True, limit: int = 10, search: str = "") -> str:
    if _gmail():
        return _gmail_check(unread_only, limit, search)
    box = _connect()
    try:
        criteria = ["UNSEEN"] if unread_only else ["ALL"]
        if search:
            q = search.replace('"', "")
            criteria = ([] if not unread_only else ["UNSEEN"]) + ["OR", "FROM", f'"{q}"', "SUBJECT", f'"{q}"']
        typ, data = box.uid("SEARCH", None, *criteria)
        uids = (data[0] or b"").split()
        if not uids:
            return "No unread emails." if unread_only and not search else "No matching emails."
        total = len(uids)
        uids = uids[-max(1, min(int(limit), 25)):][::-1]  # newest first
        out = []
        for uid in uids:
            typ, parts = box.uid("FETCH", uid, "(BODY.PEEK[]<0:12000>)")  # the start of the message is enough
            raw = next((p[1] for p in parts if isinstance(p, tuple)), b"")
            msg = email.message_from_bytes(raw)
            sender = _decode(msg.get("From"))
            name, addr = email.utils.parseaddr(sender)
            when = ""
            try:
                when = email.utils.parsedate_to_datetime(msg.get("Date")).astimezone().strftime("%a %d %b %I:%M %p")
            except Exception:
                pass
            snippet = " ".join(_body(msg).split())[:160]
            out.append(f"#{uid.decode()} | {when} | from {name or addr} | {_decode(msg.get('Subject')) or '(no subject)'}"
                       f" | {snippet}")
        head = f"{total} {'unread ' if unread_only else ''}email(s)" + (f" matching '{search}'" if search else "")
        return head + ", newest first (id | date | sender | subject | start of text):\n" + "\n".join(out)
    finally:
        try:
            box.logout()
        except Exception:
            pass


def _full(msg: email.message.Message) -> str:
    attachments = [_decode(p.get_filename()) for p in msg.walk() if p.get_filename()]
    text = _body(msg)
    return (f"From: {_decode(msg.get('From'))}\nTo: {_decode(msg.get('To'))}\nDate: {msg.get('Date')}\n"
            f"Subject: {_decode(msg.get('Subject'))}\n"
            + (f"Attachments: {', '.join(attachments)}\n" if attachments else "")
            + "\n" + (text[:8000] + ("\n[...]" if len(text) > 8000 else "")))


def read_email(email_id: str) -> str:
    if _gmail():
        mid = str(email_id).strip().lstrip("#").strip()
        if not re.fullmatch(r"[0-9a-fA-F]{8,32}", mid):
            return "Give the email's id from check_email (like #18c3f2a9b0d1e2f3)."
        raw = google.api(f"{google.GMAIL_API}/messages/{mid}", format="raw").get("raw", "")
        if not raw:
            return f"No email #{mid}."
        return _full(email.message_from_bytes(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))))
    uid = re.sub(r"\D", "", str(email_id))
    if not uid:
        return "Give the email's id number from check_email (like #1234)."
    box = _connect()
    try:
        typ, parts = box.uid("FETCH", uid, "(BODY.PEEK[])")
        raw = next((p[1] for p in parts if isinstance(p, tuple)), None)
        if not raw:
            return f"No email #{uid}."
        return _full(email.message_from_bytes(raw))
    finally:
        try:
            box.logout()
        except Exception:
            pass


# ---------------------------------------------------------------------------- calendar
_ics_cache: tuple[float, list] = (0.0, [])


def _calendars() -> list:
    global _ics_cache
    if time.time() - _ics_cache[0] < 300:
        return _ics_cache[1]
    import icalendar
    cals = []
    for url in ICS_URLS:
        url = url.replace("webcal://", "https://", 1)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "JARVIS"})
            with urllib.request.urlopen(req, timeout=20) as r:
                cals.append(icalendar.Calendar.from_ical(r.read()))
        except Exception as e:
            log.warning("calendar download failed: %s", e)
    if cals or not _ics_cache[1]:
        _ics_cache = (time.time(), cals)
    return _ics_cache[1]


def _gcal() -> bool:
    return google.has(google.CALENDAR_SCOPE)


_gcal_list: tuple[float, list[str]] = (0.0, [])


def _google_calendar_ids() -> list[str]:
    """The calendars ticked in Google Calendar's sidebar (cached for an hour)."""
    global _gcal_list
    if time.time() - _gcal_list[0] < 3600 and _gcal_list[1]:
        return _gcal_list[1]
    items = google.api(f"{google.CALENDAR_API}/users/me/calendarList", maxResults=100).get("items", [])
    ids = [c["id"] for c in items if (c.get("selected") or c.get("primary")) and not c.get("hidden")] or ["primary"]
    _gcal_list = (time.time(), ids)
    return ids


def _google_events(start: _dt.datetime, end: _dt.datetime) -> list[dict]:
    out = []
    for cal in _google_calendar_ids():
        r = google.api(f"{google.CALENDAR_API}/calendars/{urllib.parse.quote(cal, safe='')}/events",
                       timeMin=start.isoformat(), timeMax=end.isoformat(), singleEvents="true",
                       orderBy="startTime", maxResults=250)
        for ev in r.get("items", []):
            if ev.get("status") == "cancelled" or any(
                    a.get("self") and a.get("responseStatus") == "declined" for a in ev.get("attendees", [])):
                continue
            s, e = ev.get("start") or {}, ev.get("end") or {}
            if "dateTime" in s:
                st, all_day = _dt.datetime.fromisoformat(s["dateTime"]).astimezone(), False
                en = _dt.datetime.fromisoformat(e["dateTime"]).astimezone() if "dateTime" in e else None
            elif "date" in s:
                st, all_day = _dt.datetime.combine(_dt.date.fromisoformat(s["date"]), _dt.time()).astimezone(), True
                en = _dt.date.fromisoformat(e["date"]) if "date" in e else None
            else:
                continue
            if st >= end or (isinstance(en, _dt.datetime) and en <= start):  # outside the asked-for window
                continue
            out.append({"title": ev.get("summary") or "(no title)", "start": st, "end": en, "all_day": all_day,
                        "where": ev.get("location", ""), "uid": f"g:{ev.get('id')}@{st.isoformat()}"})
    return out


def events(start: _dt.datetime, end: _dt.datetime) -> list[dict]:
    import recurring_ical_events
    out = _google_events(start, end) if _gcal() else []
    seen = {(ev["title"], ev["start"]) for ev in out}  # the same calendar connected both ways: list it once
    for cal in _calendars():
        for ev in recurring_ical_events.of(cal).between(start, end):
            s, e = ev.get("DTSTART").dt, ev.get("DTEND").dt if ev.get("DTEND") else None
            all_day = not isinstance(s, _dt.datetime)
            if all_day:
                s = _dt.datetime.combine(s, _dt.time()).astimezone()
            elif s.tzinfo is None:
                s = s.astimezone()
            if isinstance(e, _dt.datetime):
                e = e.astimezone() if e.tzinfo else e.astimezone()
            if (str(ev.get("SUMMARY") or "(no title)"), s.astimezone()) in seen:
                continue
            out.append({"title": str(ev.get("SUMMARY") or "(no title)"), "start": s.astimezone(), "end": e,
                        "all_day": all_day, "where": str(ev.get("LOCATION") or ""),
                        "uid": f"{ev.get('UID')}@{s.isoformat()}"})
    out.sort(key=lambda x: x["start"])
    return out


def get_calendar(day: str = "today", days: int = 1) -> str:
    if not ICS_URLS and not _gcal():
        return ("The calendar isn't set up: say 'connect my Google account' (see README), or put your calendar's "
                "secret iCal address in .env as CALENDAR_ICS_URL.")
    today = _dt.datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    word = day.strip().lower()
    if word in ("", "today"):
        start = today
    elif word == "tomorrow":
        start = today + _dt.timedelta(days=1)
    elif word in ("week", "this week"):
        start, days = today, 7
    else:
        try:
            start = _dt.datetime.fromisoformat(day).astimezone().replace(hour=0, minute=0)
        except ValueError:
            return "Give day as today, tomorrow, this week, or YYYY-MM-DD."
    if start == today and word in ("", "today"):
        start = _dt.datetime.now().astimezone() - _dt.timedelta(hours=1)  # what's left today (and what just began)
    end = today + _dt.timedelta(days=(start.date() - today.date()).days + max(1, min(int(days), 31)))
    evs = events(start, end)
    if not evs:
        return f"Nothing on the calendar from {start:%a %d %b} to {end - _dt.timedelta(seconds=1):%a %d %b}."
    lines = []
    for ev in evs:
        when = (f"{ev['start']:%a %d %b}, all day" if ev["all_day"] else
                f"{ev['start']:%a %d %b %I:%M %p}" + (f"–{ev['end']:%I:%M %p}" if isinstance(ev["end"], _dt.datetime) else ""))
        lines.append(f"{when}: {ev['title']}" + (f" ({ev['where']})" if ev["where"] else ""))
    return "\n".join(lines)


class CalendarAlerts:
    """Says "<event> starts in 10 minutes" before each timed event. It only informs."""

    def __init__(self, alert: Callable[[str], None]):
        self.alert = alert
        self.said: set[str] = set()
        self._stop = threading.Event()

    def start(self):
        if ALERT_MINUTES > 0:  # checks each minute whether a calendar is set up (Google can be connected later)
            threading.Thread(target=self._loop, name="calendar", daemon=True).start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        offline = False
        while not self._stop.wait(60):
            if not (ICS_URLS or _gcal()):
                continue
            try:
                now = _dt.datetime.now().astimezone()
                upcoming = events(now, now + _dt.timedelta(minutes=ALERT_MINUTES + 1))
            except (OSError, google.GoogleError) as e:
                if isinstance(e, OSError) or "can't reach" in str(e):  # no internet: once, not every minute
                    if not offline:
                        log.info("calendar alerts paused: %s", e)
                    offline = True
                else:
                    log.warning("calendar alerts failed: %s", e)
                continue
            except Exception:
                log.exception("calendar alerts failed")
                continue
            if offline:
                log.info("calendar alerts back")
                offline = False
            for ev in upcoming:
                if ev["all_day"] or ev["uid"] in self.said or ev["start"] < now:
                    continue
                self.said.add(ev["uid"])
                mins = max(1, round((ev["start"] - now).total_seconds() / 60))
                where = f" in {ev['where']}" if ev["where"] else ""
                try:
                    self.alert(f"{ev['title']}{where} starts in {mins} minute{'s' if mins != 1 else ''}.")
                except Exception:
                    log.exception("calendar alert failed")
