"""Conversation archive: every exchange with JARVIS, kept on this laptop so it can answer "what did we talk about
yesterday?" or "what was that film you suggested last month?".

data/conversations.jsonl, one exchange per line, kept for good (JARVIS_HISTORY_DAYS=N keeps only the last N days).
data/journal.json holds a short summary of each day, written by the memory keeper (memory_keeper.py), so "what did
we do in October?" has an answer without reading every exchange. related() finds earlier exchanges that share
uncommon words with what the owner just said, so JARVIS has them in mind without being asked.

Never saved: exchanges that read or sent messages, email or the calendar (other people's words), and anything said
by a voice that isn't the owner's. JARVIS_CONVERSATION_ARCHIVE=off turns it off; "forget our conversations" wipes it
(and the day summaries).
"""
from __future__ import annotations

import datetime as _dt
import json
import math
import re
import threading

from settings import DATA, env, log, read_json, write_json

FILE = DATA / "conversations.jsonl"
JOURNAL = DATA / "journal.json"
ENABLED = env("JARVIS_CONVERSATION_ARCHIVE", "on").lower() not in ("off", "0", "false", "no")
KEEP_DAYS = int(env("JARVIS_HISTORY_DAYS", "0") or 0)  # 0 = keep everything
# Tools whose results are other people's words or the user's private schedule: such exchanges aren't archived.
SKIP_TOOLS = {"search_files", "rewrite_text", "expenses",
              "read_messages", "whatsapp_unread_chats", "whatsapp_read_chat", "send_message", "make_call",
              "check_email", "read_email", "get_calendar", "search_past_conversations", "recorder",
              "clipboard", "deadlines"}
RECALL_MAX = 3          # earlier exchanges related() brings up at most
RECALL_SKIP_NEWEST = 8  # the newest exchanges are still in the chat itself
_lock = threading.Lock()
_pruned = False
_cache: list[dict] | None = None  # the archive, loaded once and kept up to date
_WORD = re.compile(r"[a-z0-9']+|[ऀ-ൿ]+")
_STOP = set("""a an the and or but of to in on at for from with about into over is are was were be been am do does did
done have has had i me my you your we our it its this that these those what which who whom when where why how can
could would should will shall may might must tell told say said talk talked talking speak spoke discuss discussed
ask asked again remind remember last week weeks day days yesterday today ago earlier before time times something
anything thing things there their them they he she his her him please jarvis sir us let lets let's just about
conversation conversations chat chats""".split())


def _now() -> _dt.datetime:
    return _dt.datetime.now()


def record(user: str, reply: str, origin: str = "user", tools_used: list[str] | tuple = ()) -> bool:
    """Archive one exchange. Returns whether it was saved."""
    global _pruned
    if not ENABLED or not user.strip() or not reply.strip() or origin == "guest" or SKIP_TOOLS & set(tools_used):
        return False
    entry = {"t": _now().isoformat(timespec="seconds"), "origin": origin, "user": user.strip(), "reply": reply.strip()}
    line = json.dumps(entry, ensure_ascii=False)
    with _lock:
        try:
            FILE.parent.mkdir(parents=True, exist_ok=True)
            if not _pruned:
                _pruned = True
                _prune()
            with FILE.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError as e:
            log.warning("couldn't archive the conversation: %s", e)
            return False
        if _cache is not None:
            entry["_t"] = _dt.datetime.fromisoformat(entry["t"])
            _cache.append(entry)
        return True


def _load() -> list[dict]:
    if not FILE.exists():
        return []
    out = []
    with FILE.open(encoding="utf-8", errors="replace") as f:
        for raw in f:
            try:
                e = json.loads(raw)
                e["_t"] = _dt.datetime.fromisoformat(e["t"])
                out.append(e)
            except (ValueError, KeyError, TypeError):
                continue
    return out


def _entries() -> list[dict]:
    """The whole archive, oldest first (call with the lock held; don't change the list)."""
    global _cache
    if _cache is None:
        _cache = _load()
    return _cache


def _write(entries: list[dict]):
    global _cache
    tmp = FILE.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        for e in entries:
            f.write(json.dumps({k: v for k, v in e.items() if not k.startswith("_")}, ensure_ascii=False) + "\n")
    tmp.replace(FILE)
    _cache = None


def _prune():
    """Drop exchanges older than KEEP_DAYS, if a limit is set (called with the lock held, once per run)."""
    if KEEP_DAYS <= 0:
        return
    entries = _load()
    cutoff = _now() - _dt.timedelta(days=KEEP_DAYS)
    kept = [e for e in entries if e["_t"] >= cutoff]
    if len(kept) < len(entries):
        _write(kept)
        log.info("conversation archive: dropped %d exchanges older than %d days", len(entries) - len(kept), KEEP_DAYS)


def since(t: str = "") -> list[dict]:
    """Exchanges after the timestamp t (ISO; "" = all), oldest first, as {t, origin, user, reply}."""
    with _lock:
        entries = list(_entries())
    return [{k: v for k, v in e.items() if not k.startswith("_")} for e in entries if not t or e["t"] > t]


# ---------- day summaries ----------
def day_notes() -> dict[str, str]:
    """{"YYYY-MM-DD": "what the owner did, asked about or decided that day"}."""
    data = read_json(JOURNAL, {})
    return {k: v for k, v in data.items() if isinstance(v, str)} if isinstance(data, dict) else {}


def set_day_note(day: str, note: str) -> bool:
    try:
        day = _dt.date.fromisoformat(day.strip()[:10]).isoformat()
    except ValueError:
        return False
    note = " ".join(str(note).split())[:600]
    if not ENABLED or not note:
        return False
    with _lock:
        notes = day_notes()
        notes[day] = note
        write_json(JOURNAL, dict(sorted(notes.items())))
    return True


# ---------- searching ----------
def _terms(text: str) -> list[str]:
    return list(dict.fromkeys(w.strip("'") for w in _WORD.findall(text.lower())
                              if len(w.strip("'")) >= 2 and w.strip("'") not in _STOP))


def _stem(word: str) -> str:
    return word[:max(4, len(word) - 3)] if len(word) > 4 else word


def _matches(term: str, words: set[str]) -> int:
    """2 for the exact word, 1 for the same stem (cook / cooking / cooked), else 0."""
    if term in words:
        return 2
    stem = term[:max(4, len(term) - 3)] if len(term) > 4 else term
    return 1 if len(stem) >= 4 and any(w.startswith(stem) for w in words) else 0


def _short(text: str, n: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[:n].rsplit(" ", 1)[0] + "…"


def _fmt(e: dict) -> str:
    who = {"telegram": " (from your phone)", "routine": " (scheduled)"}.get(e.get("origin", ""), "")
    when = e["_t"].strftime("%a %d %b %Y, %I:%M %p")
    return f"[{when}{who}] You: {_short(e['user'], 220)}\n  JARVIS: {_short(e['reply'], 450)}"


def _notes_text(notes: dict[str, str], days: list[str]) -> str:
    return "\n".join(f"- {_dt.date.fromisoformat(d).strftime('%a %d %b %Y')}: {notes[d]}" for d in days)


def search(query: str = "", days: float = 30, date: str = "") -> str:
    """Find past exchanges about something. Empty query = the most recent ones in the window. Day summaries come
    first when there are any."""
    if not ENABLED:
        return "The conversation archive is turned off (JARVIS_CONVERSATION_ARCHIVE=off)."
    with _lock:
        entries = list(_entries())
    notes = day_notes()
    terms = _terms(query)
    if date:
        try:
            day = _dt.date.fromisoformat(date.strip()[:10])
        except ValueError:
            return "Give the date as YYYY-MM-DD."
        entries = [e for e in entries if e["_t"].date() == day]
        span = day.strftime("on %A %d %B")
        summary = notes.get(day.isoformat(), "")
        head = f"Summary of that day: {summary}\n" if summary else ""
        if not entries:
            return head + f"No saved exchanges {span}." if head else f"No saved conversations {span}."
    else:
        days = max(0.01, float(days or 30))
        # People are vague about time ("last week" may be 9 days ago): when searching for a topic, look a bit
        # further back, from midnight; closer matches still rank first.
        back = days + max(1.0, days * 0.5) if terms else days
        cutoff = _now() - _dt.timedelta(days=back)
        if terms:
            cutoff = cutoff.replace(hour=0, minute=0, second=0, microsecond=0)
        entries = [e for e in entries if e["_t"] >= cutoff]
        span = "today" if days <= 1 and not terms else f"in the last {back if terms else days:g} days"
        in_window = sorted(d for d in notes if d >= cutoff.date().isoformat())
        if terms:
            hits = [d for d in in_window if any(_matches(t, set(_terms(notes[d]))) for t in terms)]
            head = f"Day summaries that mention it:\n{_notes_text(notes, hits[-6:])}\n" if hits else ""
        else:
            head = f"Day summaries {span}:\n{_notes_text(notes, in_window[-14:])}\n" if in_window and days > 1 else ""
        if not entries:
            return head + f"No saved exchanges {span}." if head else f"No saved conversations {span}."
    if not terms:
        recent = entries[-12:]
        return head + f"The last {len(recent)} exchange(s) {span}, oldest first:\n" + "\n".join(_fmt(e) for e in recent)
    scored = []
    newest = entries[-1]["_t"]
    for i, e in enumerate(entries):
        user_words = set(_terms(e["user"]))
        words = user_words | set(_terms(e["reply"]))
        hits = [_matches(t, words) for t in terms]
        found = sum(1 for h in hits if h)
        if not found:  # any keyword counts (models add synonyms); the best matches come first
            continue
        score = sum(hits) + sum(1 for t in terms if _matches(t, user_words)) * 0.5  # the user's own words count more
        age_days = (newest - e["_t"]).total_seconds() / 86400
        scored.append((found, score - age_days * 0.01, i))
    if not scored:
        return head + f"No exchange about '{query}' {span}." if head else \
            f"Nothing about '{query}' in the saved conversations {span}."
    best = sorted(scored, reverse=True)[:8]
    picked = [entries[i] for _, _, i in sorted(best, key=lambda s: s[2])]  # oldest first
    return head + f"{len(picked)} matching exchange(s) {span}, oldest first:\n" + "\n".join(_fmt(e) for e in picked)


def _words(e: dict) -> tuple[set[str], set[str]]:
    """(the owner's words, the stems of every word in the exchange), worked out once per exchange."""
    if "_w" not in e:
        user = set(_terms(e["user"]))
        e["_w"] = (user, {_stem(w) for w in user | set(_terms(e["reply"]))})
    return e["_w"]


def related(text: str, skip_newest: int = RECALL_SKIP_NEWEST, limit: int = RECALL_MAX) -> str:
    """Earlier exchanges that share uncommon words with what the owner just said (a word found in most exchanges
    counts for little), as a short note for the prompt; "" when nothing matches well enough."""
    if not ENABLED:
        return ""
    terms = [t for t in _terms(text) if len(t) >= 3]
    if not terms:
        return ""
    with _lock:
        entries = _entries()
        pool = entries[:-skip_newest] if skip_newest else entries[:]
        if not pool:
            return ""
        stems = {t: _stem(t) for t in terms}
        sets = [_words(e) for e in pool]
    n = len(pool)
    weight = {}
    for t, s in stems.items():
        df = sum(1 for _, ws in sets if s in ws)
        weight[t] = math.log((n + 1) / (df + 1))  # rare words weigh most; a word in every exchange weighs ~0
    scored = []
    for i, (user, ws) in enumerate(sets):
        found = [t for t, s in stems.items() if s in ws]
        if not found:
            continue
        score = sum(weight[t] * (1.25 if t in user else 1.0) for t in found)
        strong = len(found) == 1 and len(found[0]) >= 5 and weight[found[0]] >= math.log((n + 1) / 3)
        if (len(found) >= 2 and score >= 4.0) or strong:
            scored.append((score, i))
    if not scored:
        return ""
    best = sorted(sorted(scored, reverse=True)[:limit], key=lambda s: s[1])  # oldest first
    lines = []
    for _, i in best:
        e = pool[i]
        lines.append(f"[{e['_t'].strftime('%a %d %b %Y')}] Owner: {_short(e['user'], 160)} | "
                     f"You: {_short(e['reply'], 260)}")
    return "\n".join(lines)


def forget(days: float = 0) -> str:
    """Delete the archive and its day summaries: everything (days=0) or just the last N days."""
    global _cache
    with _lock:
        notes = day_notes()
        if not FILE.exists() and not notes:
            return "There are no saved conversations."
        if not days or float(days) <= 0:
            n = len(_load())
            FILE.unlink(missing_ok=True)
            JOURNAL.unlink(missing_ok=True)
            _cache = None
            return f"Deleted all {n} saved exchange(s)" + (f" and {len(notes)} day summaries." if notes else ".")
        cutoff = _now() - _dt.timedelta(days=float(days))
        entries = _load()
        kept = [e for e in entries if e["_t"] < cutoff]
        _write(kept)
        dropped = [d for d in notes if d >= cutoff.date().isoformat()]
        if dropped:
            write_json(JOURNAL, {d: v for d, v in notes.items() if d not in dropped})
        return f"Deleted {len(entries) - len(kept)} exchange(s) from the last {float(days):g} day(s)."
