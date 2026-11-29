"""Task Observer: JARVIS notices where it falls short, and turns that into small improvements the owner approves.

Adapted from Task Observer, "One Skill to Rule Them All", by Eoghan Henn and contributors (CC BY 4.0,
github.com/rebelytics/one-skill-to-rule-them-all): the method is theirs, the machinery is JARVIS's own; see
task-observer-skill/README.md for what changed.

While JARVIS works, it logs observations to data/observations.jsonl (on this laptop only):
  correction  the owner's next words correct the last answer ("no, I meant...", "that's wrong", "try again")
  retry       the owner says the same thing again within RETRY_SECONDS (misheard, or it didn't work)
  tool_error  a tool failed
  failed      no model could answer
  stuck       a request ran out of steps
  slow        a request took longer than SLOW_SECONDS
Requests the owner repeats on several days (automation candidates) are found in the archive at review time.

"Review your observations" (task_observer action "review") groups them with their evidence; the brain proposes one
small change per pattern, each with its evidence and a reason, and changes nothing until the owner says yes. Changes
JARVIS can make itself go through its normal tools; code changes go to data/observer_report.md for Claude Code.

Privacy: only the owner's own requests are observed (never a guest's voice, never background jobs). For a request
that read or sent messages, email or the calendar, only the tool names are kept, never the words. Nothing leaves the
laptop except, during a review the owner asks for, the observations themselves (to the AI that answers them).
JARVIS_TASK_OBSERVER=off turns it off; "forget your observations" (action "forget") deletes the log.
"""
from __future__ import annotations

import collections
import datetime as _dt
import json
import re
import threading
import time

from settings import DATA, HERE, env, log, read_json, write_json

FILE = DATA / "observations.jsonl"
STATE = DATA / "observer_state.json"
REPORT = DATA / "observer_report.md"
SKILL_FILE = HERE / "task-observer-skill" / "SKILL.md"
ENABLED = env("JARVIS_TASK_OBSERVER", "on").lower() not in ("off", "0", "false", "no")
OBSERVED = {"user", "follow_up", "telegram", "phone_app", "routine"}
SLOW_SECONDS = 20.0
RETRY_SECONDS = 120
CORRECT_SECONDS = 300   # a correction counts if it comes within this long of the answer
KEEP = 2000             # observations kept at most (the oldest go first)
NUDGE_AT = 5            # open observations that earn a mention after a week without a review
PRIVATE = {"read_messages", "whatsapp_unread_chats", "whatsapp_read_chat", "send_message", "make_call",
           "check_email", "read_email", "get_calendar", "answer_for_me", "call_for_me", "clipboard", "expenses",
           "search_files", "rewrite_text", "recorder", "deadlines"}
CORRECTION = re.compile(
    r"^(?:no\b(?![, ]*(?:thanks|thank you|need|problem|worries))|nope\b|not that\b|wrong\b|that'?s (?:not|wrong)\b|"
    r"you (?:didn'?t|did not|got it wrong|misheard|misunderstood)\b|i (?:said|meant|asked(?: for| you)?)\b|"
    r"it (?:didn'?t|did not|doesn'?t|does not) work|still (?:not|doesn'?t|didn'?t|wrong)\b|try again\b|"
    r"why did you\b|that'?s not what\b|not what i\b)", re.I)
HEADER = """How to run this in JARVIS: follow the instructions below with the observations at the end. Read-only until \
the owner approves a proposal."""
_lock = threading.Lock()
_last: dict = {}  # the previous exchange: {t, said, reply, used, origin}


def _short(text: str, n: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[:n].rsplit(" ", 1)[0] + "…"


def _state() -> dict:
    data = read_json(STATE, {})
    return data if isinstance(data, dict) else {}


def _load() -> list[dict]:
    if not FILE.exists():
        return []
    out = []
    with FILE.open(encoding="utf-8", errors="replace") as f:
        for raw in f:
            try:
                out.append(json.loads(raw))
            except ValueError:
                continue
    return out


def note(kind: str, area: str = "conversation", said: str = "", reply: str = "", detail: str = "",
         origin: str = "user", used=(), private: bool = False) -> dict | None:
    """Log one observation. private = the exchange touched other people's words: keep only the tool names."""
    if not ENABLED or origin not in OBSERVED:
        return None
    private = private or bool(PRIVATE & set(used))
    with _lock:
        state = _state()
        oid = int(state.get("next_id", 1))
        entry = {"id": oid, "t": _dt.datetime.now().isoformat(timespec="seconds"), "kind": kind, "area": area,
                 "said": "" if private else _short(said, 160), "reply": "" if private else _short(reply, 200),
                 "detail": _short(detail, 200), "tools": sorted(set(used))[:8], "origin": origin}
        try:
            FILE.parent.mkdir(parents=True, exist_ok=True)
            with FILE.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            state["next_id"] = oid + 1
            write_json(STATE, state)
            if oid % 200 == 0:
                _trim()
        except OSError as e:
            log.info("task observer: couldn't save an observation (%s)", e)
            return None
    log.info("observed: %s (%s)", kind, area)
    return entry


def _trim():
    entries = _load()
    if len(entries) > KEEP:
        tmp = FILE.with_suffix(".tmp")
        tmp.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries[-KEEP:]), encoding="utf-8")
        tmp.replace(FILE)


# ---------- what the brain tells it ----------
def heard(text: str, origin: str = "user"):
    """A new request: is it a correction of the last answer, or the same request again?"""
    import setup_advisor
    if not ENABLED or origin not in OBSERVED or not _last or _last.get("origin") == "routine":
        return
    gap = time.time() - _last["t"]
    said = text.strip()
    if gap <= CORRECT_SECONDS and CORRECTION.search(said):
        area = _last["used"][-1] if _last["used"] else "conversation"
        note("correction", area, _last["said"], _last["reply"], f"then the owner said: {said}", origin,
             _last["used"], _last["private"])
    elif gap <= RETRY_SECONDS and len(said.split()) >= 2 and setup_advisor.normal(said) == setup_advisor.normal(
            _last["said"]) and setup_advisor.normal(said):
        area = _last["used"][-1] if _last["used"] else "conversation"
        note("retry", area, _last["said"], _last["reply"], "the owner asked the same thing again", origin,
             _last["used"], _last["private"])


def answered(text: str, reply: str, origin: str, used, seconds: float, failed: bool = False, stuck: bool = False):
    """A request finished: note a failure, a stuck or slow request, and remember it for heard()."""
    global _last
    if not ENABLED or origin not in OBSERVED:
        return
    used = list(used)
    private = bool(PRIVATE & set(used))
    if failed:
        note("failed", "models", text, reply, "no model could answer", origin, used, private)
    elif stuck:
        note("stuck", used[-1] if used else "conversation", text, reply, f"ran out of steps after {len(used)} tools",
             origin, used, private)
    elif seconds >= SLOW_SECONDS:
        tools_text = ", ".join(collections.Counter(used).keys()) or "no tools"
        note("slow", used[-1] if used else "models", text, reply, f"took {seconds:.0f} s ({tools_text})", origin,
             used, private)
    _last = {"t": time.time(), "said": text, "reply": reply, "used": used, "origin": origin, "private": private}


def tool_failed(name: str, output, origin: str = "user", said: str = ""):
    private = name in PRIVATE
    detail = "failed" if private else f"failed: {_short(output, 160)}"
    note("tool_error", name, said, "", detail, origin, [name], private)


# ---------- review ----------
def open_items() -> list[dict]:
    done = set(_state().get("resolved", []))
    return [e for e in _load() if e.get("id") not in done]


def summary(items: list[dict] | None = None, repeats: list[dict] | None = None) -> str:
    """Open observations grouped by pattern (kind + area), with counts and up to three examples each."""
    items = open_items() if items is None else items
    groups: dict[tuple, list[dict]] = collections.defaultdict(list)
    for e in items:
        groups[(e["kind"], e["area"])].append(e)
    lines = []
    if groups:
        lines.append(f"Open observations ({len(items)}), grouped:")
        for (kind, area), es in sorted(groups.items(), key=lambda g: len(g[1]), reverse=True):
            first, last = es[0]["t"][:10], es[-1]["t"][:10]
            when = first if first == last else f"{first} to {last}"
            lines.append(f"- {kind} / {area}: {len(es)} time(s), {when}; ids {', '.join(str(e['id']) for e in es[-12:])}")
            for e in es[-3:]:
                bits = [f'owner: "{e["said"]}"' if e.get("said") else "", f'JARVIS: "{e["reply"]}"' if e.get("reply")
                        else "", e.get("detail", ""), f"tools: {', '.join(e['tools'])}" if e.get("tools") else ""]
                lines.append("    " + "; ".join(b for b in bits if b))
    else:
        lines.append("No open observations.")
    if repeats is None:
        import conversations
        import setup_advisor
        cutoff = (_dt.datetime.now() - _dt.timedelta(days=30)).isoformat(timespec="seconds")
        repeats = setup_advisor.repeated([e for e in conversations.since(cutoff) if e.get("origin") in OBSERVED])
    repeats = [r for r in repeats if r["days"] >= 3][:8]
    if repeats:
        lines.append("Requests repeated on 3+ days in the last 30 (automation candidates):")
        lines += [f'- "{r["gist"]}" x{r["count"]} on {r["days"]} days' for r in repeats]
    return "\n".join(lines)


def instructions() -> str:
    text = SKILL_FILE.read_text(encoding="utf-8").replace("\r\n", "\n")
    text = re.sub(r"\A---\n.*?\n---\n", "", text, flags=re.S)
    return re.sub(r"<!--.*?-->\n?", "", text, flags=re.S).strip()


def due_for_review() -> bool:
    """Worth a mention: enough open observations and no review for a week."""
    if not ENABLED:
        return False
    last = _state().get("last_review", "")
    stale = not last or _dt.datetime.now() - _dt.datetime.fromisoformat(last) >= _dt.timedelta(days=7)
    return stale and len(open_items()) >= NUDGE_AT


def _ids(text: str) -> list[int]:
    return [int(n) for n in re.findall(r"\d+", str(text or ""))]


def task_observer(action: str = "review", ids: str = "", text: str = "") -> str:
    if not ENABLED:
        return "The task observer is turned off (JARVIS_TASK_OBSERVER=off)."
    action = (action or "review").strip().lower()
    if action == "review":
        with _lock:
            state = _state()
            state["last_review"] = _dt.datetime.now().isoformat(timespec="seconds")
            write_json(STATE, state)
        return f"{HEADER}\n\n{instructions()}\n\n{summary()}"
    if action == "list":
        return summary()
    if action == "resolve":
        wanted = _ids(ids)
        if not wanted:
            return "Say which observations (their numbers) were dealt with."
        known = {e["id"] for e in _load()}
        with _lock:
            state = _state()
            resolved = set(state.get("resolved", [])) | (set(wanted) & known)
            state["resolved"] = sorted(resolved)
            write_json(STATE, state)
        return f"Marked {len(set(wanted) & known)} observation(s) as dealt with."
    if action == "report":
        if not text.strip():
            return "Give the approved proposals (with their evidence) as text."
        stamp = _dt.datetime.now().strftime("%Y-%m-%d %H:%M")
        with REPORT.open("a", encoding="utf-8") as f:
            f.write(f"\n## {stamp}: approved improvements\n\n{text.strip()}\n\n### Evidence\n\n```\n"
                    f"{summary(repeats=[])}\n```\n")
        return f"Saved to {REPORT} for Claude Code to work through."
    if action == "forget":
        with _lock:
            FILE.unlink(missing_ok=True)
            state = _state()
            state.pop("resolved", None)
            write_json(STATE, state)
        return "Deleted all observations."
    return "Actions: review, list, resolve (ids), report (text), forget."
