"""The memory keeper: JARVIS remembers everything worth keeping, without being told to.

Every so often, while JARVIS is idle, it reads its newest conversations with the owner (from the conversation archive,
conversations.py) and keeps for good what's worth knowing next time:
- facts about the owner and their life (people, plans and dates, projects, decisions, likes and dislikes, habits) go
  to long-term memory (memory.py), marked "learnt"; a fact that has changed replaces the old one;
- a short summary of each day goes to the archive's day notes, so "what did we do last month?" has an answer.

When: after DIGEST_AFTER new exchanges, or once the oldest unread one is DIGEST_HOURS old, and only after IDLE_SECONDS
without a new exchange. One call to the free models per batch of up to BATCH exchanges; the archive from before the
keeper existed is read a batch at a time too, so it learns from that as well.

Privacy: it reads only what the archive kept (never exchanges that read or sent messages, email or the calendar, and
nothing from a voice that isn't the owner's), sends it to the same free AI models that answer the owner, and never
saves passwords, PINs, one-time codes or card, bank, ID or phone numbers. JARVIS_MEMORY_KEEPER=off turns it off;
"forget that ..." removes a fact; "forget our conversations" deletes the archive and the day notes.
"""
from __future__ import annotations

import datetime as _dt
import json
import re
import threading
import time

import conversations
import empathy
from settings import DATA, env, log, read_json, write_json

STATE = DATA / "memory_keeper.json"
ENABLED = env("JARVIS_MEMORY_KEEPER", "on").lower() not in ("off", "0", "false", "no")
DIGEST_AFTER = 10       # new exchanges that make a digest due
DIGEST_HOURS = 3.0      # ... or the oldest unread exchange is this old
IDLE_SECONDS = 180      # and nothing new was said for this long
BATCH = 40              # exchanges read in one call
CHECK_EVERY = 60        # seconds between checks
RETRY_AFTER = 1800      # seconds to wait after a failed digest
FIRST_CHECK = 300       # seconds after start before the first check (JARVIS is busy starting up)
MAX_NEW_FACTS = 10
SECRET_WORDS = re.compile(r"\b(passwords?|passcodes?|pins?|otp|one[- ]time|verification code|cvv|card number|"
                          r"account number|ifsc|aadhaa?r|pan (?:card|number)|passport number|ssn|api key|"
                          r"tokens?|secret)\b", re.I)
_NUMBER = re.compile(r"\d[\d ()+-]*\d")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SYSTEM = """You keep the long-term memory of JARVIS, a personal assistant, about its owner. From the conversation \
excerpts, pick out what will still be worth knowing months from now:
- who the owner is; the people in their life (names and how they're related); where they live, study and work;
- their projects, goals and plans, and deadlines or events with absolute dates (work dates out from the timestamps);
- decisions they made; preferences, likes and dislikes; habits and routines; the devices, apps and services they use.
Skip: one-off requests (the weather, a song, opening an app, a fact looked up), general knowledge, anything JARVIS \
suggested that the owner didn't take up, and every secret (passwords, PINs, one-time codes, card, bank, ID or phone \
numbers). Lines marked (scheduled) are reminders the owner set earlier.
Write each fact as one short sentence in the third person ("Studies computer science at Vel Tech."), with absolute \
dates. Don't repeat a saved fact; if one has changed, give its number in "replaces". At most 10 facts; none is fine.
Also summarise each day that appears: 1-3 sentences on what the owner did, asked about or decided (extend the \
summary already saved for that day, if there is one; skip trivial chit-chat).
And list upcoming events in the owner's life that a caring friend would ask about afterwards (an exam, interview, \
match, trip, performance, doctor's appointment, a big meeting), with the event's date and a few words naming it \
("the maths exam"); only events with a date you can work out.
Reply with JSON only: {"facts": [{"text": "...", "replaces": null}], "days": {"YYYY-MM-DD": "..."}, \
"checkins": [{"date": "YYYY-MM-DD", "about": "..."}]}"""

_lock = threading.Lock()
_thread: threading.Thread | None = None


def secret(text: str) -> bool:
    """A password-like word, or a long number (phone, card, account, ID) that isn't a date."""
    if SECRET_WORDS.search(text):
        return True
    return any(sum(c.isdigit() for c in n) >= 7 and not _DATE.match(n.strip()) for n in _NUMBER.findall(text))


def _state() -> dict:
    data = read_json(STATE, {})
    return data if isinstance(data, dict) else {}


def pending() -> list[dict]:
    """Archived exchanges the keeper hasn't read yet, oldest first."""
    return conversations.since(_state().get("done_until", ""))


def due(entries: list[dict], now: _dt.datetime | None = None) -> bool:
    if not entries:
        return False
    now = now or _dt.datetime.now()
    newest = _dt.datetime.fromisoformat(entries[-1]["t"])
    oldest = _dt.datetime.fromisoformat(entries[0]["t"])
    if (now - newest).total_seconds() < IDLE_SECONDS:
        return False  # the owner is in the middle of something
    return len(entries) >= DIGEST_AFTER or (now - oldest).total_seconds() >= DIGEST_HOURS * 3600


def _short(text: str, n: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[:n].rsplit(" ", 1)[0] + "…"


def _request(memory, batch: list[dict]) -> str:
    facts = "\n".join(f"#{f['id']} {f['text']}" for f in memory.facts) or "(none yet)"
    days = sorted({e["t"][:10] for e in batch})
    notes = conversations.day_notes()
    saved = "\n".join(f"{d}: {notes[d]}" for d in days if d in notes) or "(none)"
    lines = []
    for e in batch:
        when = e["t"][:16].replace("T", " ")
        tag = " (scheduled)" if e.get("origin") == "routine" else " (from the phone)" if e.get("origin") in (
            "telegram", "phone_app") else ""
        lines.append(f"[{when}]{tag} Owner: {_short(e['user'], 300)}\nJARVIS: {_short(e['reply'], 400)}")
    return (f"Saved facts:\n{facts}\n\nDay summaries already saved:\n{saved}\n\n"
            f"Conversations (oldest first):\n" + "\n".join(lines))


def _json(text: str) -> dict:
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON in the answer")
    data = json.loads(text[start:end + 1])
    if not isinstance(data, dict):
        raise ValueError("the answer isn't a JSON object")
    return data


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]{3,}", text.lower()))


def _near_duplicate(text: str, facts: list[dict]) -> bool:
    new = _words(text)
    for f in facts:
        old = _words(f["text"])
        if new and old and len(new & old) / len(new | old) >= 0.8:
            return True
    return False


def apply(memory, data: dict, batch: list[dict]) -> tuple[int, int, int]:
    """Save what the model picked out. Returns (facts added, facts updated, days summarised)."""
    added = updated = days = 0
    ids = {f["id"] for f in memory.facts}
    facts = data.get("facts") if isinstance(data.get("facts"), list) else []
    for item in facts[:MAX_NEW_FACTS]:
        if isinstance(item, str):
            item = {"text": item}
        if not isinstance(item, dict):
            continue
        text = " ".join(str(item.get("text") or "").split())
        if not 8 <= len(text) <= 220 or secret(text):
            continue
        old = item.get("replaces")
        try:
            old = int(str(old).lstrip("#")) if old not in (None, "", "null") else None
        except ValueError:
            old = None
        if old in ids:
            if memory.replace(old, text):
                updated += 1
            continue
        if _near_duplicate(text, memory.facts):
            continue
        if memory.add(text, source="learnt").startswith("Remembered"):
            added += 1
    seen = {e["t"][:10] for e in batch}
    notes = data.get("days") if isinstance(data.get("days"), dict) else {}
    for day, note in notes.items():
        if str(day)[:10] in seen and isinstance(note, str) and not secret(note):
            days += conversations.set_day_note(str(day), note)
    events = data.get("checkins") if isinstance(data.get("checkins"), list) else []
    earliest = min(seen) if seen else ""
    for item in events[:5]:  # (empathy.py asks how each went, once, after the date)
        if isinstance(item, dict) and str(item.get("date", ""))[:10] >= earliest and not secret(str(item)):
            empathy.add_checkin(str(item.get("date", "")), str(item.get("about", "")))
    return added, updated, days


def digest(memory, batch: list[dict] | None = None, ask=None) -> str:
    """Read a batch of unread exchanges and keep what's worth keeping. ask(prompt, system) -> text (the brain's
    one-off call by default)."""
    if batch is None:
        batch = pending()[:BATCH]
    if not batch:
        return "Nothing new to learn from."
    if ask is None:
        import brain
        ask = lambda prompt, system: brain.complete(prompt, system, max_tokens=2000, timeout=90)  # noqa: E731
    with _lock:
        answer = ask(_request(memory, batch), SYSTEM)
        data = _json(answer)
        added, updated, days = apply(memory, data, batch)
        state = _state()
        state.update(done_until=batch[-1]["t"], last_run=_dt.datetime.now().isoformat(timespec="seconds"),
                     learnt=state.get("learnt", 0) + added + updated)
        write_json(STATE, state)
    log.info("memory keeper: read %d exchanges: %d new facts, %d updated, %d day summaries",
             len(batch), added, updated, days)
    return f"Read {len(batch)} exchanges: {added} new facts, {updated} updated, {days} day summaries."


def _run(memory):
    time.sleep(FIRST_CHECK)
    while True:
        wait = CHECK_EVERY
        try:
            todo = pending()
            if due(todo):  # (a backlog, like the archive from before the keeper, is read a batch per check)
                digest(memory, todo[:BATCH])
        except Exception as e:
            log.info("memory keeper: couldn't read the latest conversations (%s): trying again later",
                     type(e).__name__)
            wait = RETRY_AFTER
        time.sleep(wait)


def start(memory):
    """Start the background keeper (once)."""
    global _thread
    if not ENABLED or not conversations.ENABLED or memory is None or _thread is not None:
        return
    _thread = threading.Thread(target=_run, args=(memory,), name="memory-keeper", daemon=True)
    _thread.start()
