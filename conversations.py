"""Conversation archive: every exchange with JARVIS, kept on this laptop so it can answer "what did we talk about
yesterday?" or "what was that film you suggested last week?".

data/conversations.jsonl, one exchange per line, kept for JARVIS_HISTORY_DAYS days (default 180). Never saved:
exchanges that read or sent messages, email or the calendar (other people's words), and anything said by a voice
that isn't the owner's. JARVIS_CONVERSATION_ARCHIVE=off turns it off; "forget our conversations" wipes it.
"""
from __future__ import annotations

import datetime as _dt
import json
import re
import threading

from settings import DATA, env, log

FILE = DATA / "conversations.jsonl"
ENABLED = env("JARVIS_CONVERSATION_ARCHIVE", "on").lower() not in ("off", "0", "false", "no")
KEEP_DAYS = int(env("JARVIS_HISTORY_DAYS", "180") or 180)
# Tools whose results are other people's words or the user's private schedule: such exchanges aren't archived.
SKIP_TOOLS = {"search_files", "rewrite_text", "expenses",
              "read_messages", "whatsapp_unread_chats", "whatsapp_read_chat", "send_message", "make_call",
              "check_email", "read_email", "get_calendar", "search_past_conversations", "recorder",
              "clipboard", "deadlines"}
_lock = threading.Lock()
_pruned = False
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
    line = json.dumps({"t": _now().isoformat(timespec="seconds"), "origin": origin, "user": user.strip(),
                       "reply": reply.strip()}, ensure_ascii=False)
    with _lock:
        try:
            FILE.parent.mkdir(parents=True, exist_ok=True)
            if not _pruned:
                _pruned = True
                _prune()
            with FILE.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
            return True
        except OSError as e:
            log.warning("couldn't archive the conversation: %s", e)
            return False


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


def _write(entries: list[dict]):
    tmp = FILE.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        for e in entries:
            f.write(json.dumps({k: v for k, v in e.items() if k != "_t"}, ensure_ascii=False) + "\n")
    tmp.replace(FILE)


def _prune():
    """Drop exchanges older than KEEP_DAYS (called with the lock held, once per run)."""
    entries = _load()
    cutoff = _now() - _dt.timedelta(days=KEEP_DAYS)
    kept = [e for e in entries if e["_t"] >= cutoff]
    if len(kept) < len(entries):
        _write(kept)
        log.info("conversation archive: dropped %d exchanges older than %d days", len(entries) - len(kept), KEEP_DAYS)


def _terms(text: str) -> list[str]:
    return list(dict.fromkeys(w.strip("'") for w in _WORD.findall(text.lower())
                              if len(w.strip("'")) >= 2 and w.strip("'") not in _STOP))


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


def search(query: str = "", days: float = 30, date: str = "") -> str:
    """Find past exchanges about something. Empty query = the most recent ones in the window."""
    if not ENABLED:
        return "The conversation archive is turned off (JARVIS_CONVERSATION_ARCHIVE=off)."
    with _lock:
        entries = _load()
    if date:
        try:
            day = _dt.date.fromisoformat(date.strip()[:10])
        except ValueError:
            return "Give the date as YYYY-MM-DD."
        entries = [e for e in entries if e["_t"].date() == day]
        span = day.strftime("on %A %d %B")
    else:
        days = max(0.01, float(days or 30))
        terms = _terms(query)
        # People are vague about time ("last week" may be 9 days ago): when searching for a topic, look a bit
        # further back, from midnight; closer matches still rank first.
        back = days + max(1.0, days * 0.5) if terms else days
        cutoff = _now() - _dt.timedelta(days=back)
        if terms:
            cutoff = cutoff.replace(hour=0, minute=0, second=0, microsecond=0)
        entries = [e for e in entries if e["_t"] >= cutoff]
        span = "today" if days <= 1 and not terms else f"in the last {back if terms else days:g} days"
    if not entries:
        return f"No saved conversations {span}."
    terms = _terms(query)
    if not terms:
        recent = entries[-12:]
        return f"The last {len(recent)} exchange(s) {span}, oldest first:\n" + "\n".join(_fmt(e) for e in recent)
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
        return f"Nothing about '{query}' in the saved conversations {span}."
    best = sorted(scored, reverse=True)[:8]
    picked = [entries[i] for _, _, i in sorted(best, key=lambda s: s[2])]  # oldest first
    return (f"{len(picked)} matching exchange(s) {span}, oldest first:\n" + "\n".join(_fmt(e) for e in picked))


def forget(days: float = 0) -> str:
    """Delete the archive: everything (days=0) or just the last N days."""
    with _lock:
        if not FILE.exists():
            return "There are no saved conversations."
        if not days or float(days) <= 0:
            n = len(_load())
            FILE.unlink(missing_ok=True)
            return f"Deleted all {n} saved exchange(s)."
        cutoff = _now() - _dt.timedelta(days=float(days))
        entries = _load()
        kept = [e for e in entries if e["_t"] < cutoff]
        _write(kept)
        return f"Deleted {len(entries) - len(kept)} exchange(s) from the last {float(days):g} day(s)."
