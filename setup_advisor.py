"""JARVIS Setup: recommends the automations that would save the owner the most time (routines, watchers, learnt skills,
skill packs, connections, background jobs, settings), from how they actually use JARVIS.

Adapted from Anthropic's Claude Code Setup plugin (the claude-automation-recommender skill, Apache 2.0): the
instructions live in jarvis-setup-skill/ (see its README for what changed). Where the original reads a codebase, this
reads a usage profile built here on the laptop from the conversation archive and JARVIS's log: requests the owner
repeats (how often, on how many days, at what time), the tools used most, and what's already set up. The jarvis_setup
tool hands the brain the instructions plus the profile, and the brain writes the recommendations.

Read-only: nothing is set up until the owner picks a recommendation, and then the normal tools do it. The profile
goes to the AI that answers the owner (it holds only their own requests to JARVIS; the archive never keeps
messages, email or the calendar).
"""
from __future__ import annotations

import collections
import datetime as _dt
import re
import statistics

import conversations
from settings import DATA, HERE, env

PACK = HERE / "jarvis-setup-skill"
SKILL_FILE = PACK / "skills" / "jarvis-automation-recommender" / "SKILL.md"
LOG_FILES = (DATA / "jarvis.log", DATA / "jarvis.log.1", DATA / "jarvis.log.2")
OWNER = {"user", "follow_up", "telegram", "phone_app"}
DAYS = 60
ENABLED = env("JARVIS_SETUP_ADVISOR", "on").lower() not in ("off", "0", "false", "no")
HEADER = """How to run this in JARVIS (it was written as a Claude Code skill): follow the instructions below, using the \
usage profile at the end. Read-only: don't call schedule_routine, watch, skills or any other tool to set something up \
now; wait until the owner picks a recommendation, then set up that one the normal way."""
_TAG = re.compile(r"^\s*(?:\[[^\]]*\]\s*)+")
_FILLER = re.compile(r"^(?:(?:hey|ok|okay|please|jarvis|sir|can you|could you|would you|will you|i want you to|"
                     r"i need you to)\b[\s,]*)+")
_TOOL_LINE = re.compile(r"\btool (\w+)\(")


def normal(text: str) -> str:
    """A request reduced to its gist, so "Jarvis, what's the weather?" and "what's the weather" count as one."""
    t = _TAG.sub("", text.lower())
    t = re.sub(r"[^a-zऀ-ൿ' ]+", " ", t)
    t = _FILLER.sub("", " ".join(t.split())).strip()
    return " ".join(t.split()[:6])


def repeated(entries: list[dict], least: int = 3) -> list[dict]:
    """Requests asked at least `least` times: [{gist, count, days, hour, weekdays, example}], most frequent first.
    hour = the usual hour (0-23) when at least 60% fall within an hour of it, else None."""
    groups: dict[str, list[dict]] = collections.defaultdict(list)
    for e in entries:
        key = normal(e.get("user", ""))
        if len(key) >= 3:
            groups[key].append(e)
    out = []
    for key, items in groups.items():
        if len(items) < least:
            continue
        times = [_dt.datetime.fromisoformat(e["t"]) for e in items]
        hours = [t.hour + t.minute / 60 for t in times]
        mid = statistics.median(hours)
        near = sum(1 for h in hours if abs(h - mid) <= 1)
        out.append({"gist": key, "count": len(items), "days": len({t.date() for t in times}),
                    "hour": round(mid) % 24 if near >= 0.6 * len(hours) else None,
                    "weekdays": sum(1 for t in times if t.weekday() < 5) / len(times),
                    "example": " ".join(items[-1]["user"].split())[:90]})
    return sorted(out, key=lambda r: (r["count"], r["days"]), reverse=True)


def _when(r: dict) -> str:
    parts = []
    if r["hour"] is not None:
        h = r["hour"]
        parts.append(f"usually around {h % 12 or 12} {'am' if h < 12 else 'pm'}")
    else:
        parts.append("at different times")
    if r["count"] >= 4 and r["weekdays"] >= 0.85:
        parts.append("mostly on weekdays")
    elif r["count"] >= 4 and r["weekdays"] <= 0.3:
        parts.append("mostly at weekends")
    return ", ".join(parts)


def tool_counts(files=LOG_FILES, top: int = 15) -> list[tuple[str, int]]:
    """The tools used most, counted from JARVIS's log (names only)."""
    counts: collections.Counter = collections.Counter()
    for path in files:
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                for line in f:
                    m = _TOOL_LINE.search(line)
                    if m:
                        counts[m.group(1)] += 1
        except OSError:
            continue
    return counts.most_common(top)


def _setup_state() -> list[str]:
    """What's already set up, one line each; every probe is cheap and read-only (the phone isn't contacted)."""
    import tools
    lines = []
    probes = [
        ("Routines", lambda: tools.ROUTINES.list_text() if tools.ROUTINES else "(unavailable)"),
        ("Watchers", lambda: tools.list_watches()),
        ("Learnt skills", lambda: __import__("skills").list_skills()),
        ("Google account (email, calendar)",
         lambda: "connected" if __import__("google_account").connected() else "not connected"),
        ("Phone", lambda: "connected" if __import__("phone")._serial else
         "paired before, not connected now" if __import__("phone").STATE_FILE.exists() else "never paired"),
        ("Telegram bot", lambda: "set up" if __import__("telegram_bot").TOKEN else "not set up"),
        ("JARVIS Cloud", lambda: "set up" if __import__("cloud").configured() else "not set up"),
    ]
    for name, probe in probes:
        try:
            value = " ".join(str(probe()).split())
        except Exception:
            value = "(couldn't check)"
        lines.append(f"- {name}: {value[:400]}")
    return lines


def profile(days: int = DAYS, entries: list[dict] | None = None, tools_used=None, setup=None) -> str:
    """The usage profile the recommendations are built on (all worked out on this laptop)."""
    if entries is None:
        cutoff = (_dt.datetime.now() - _dt.timedelta(days=days)).isoformat(timespec="seconds")
        entries = [e for e in conversations.since(cutoff) if e.get("origin") in OWNER]
    lines = [f"Usage profile (last {days} days, from this laptop's conversation archive and log):"]
    if entries:
        active = len({e["t"][:10] for e in entries})
        phone = sum(1 for e in entries if e.get("origin") in ("telegram", "phone_app"))
        lines.append(f"- {len(entries)} requests from the owner on {active} days "
                     f"(about {len(entries) / max(active, 1):.0f} on an active day); {phone} came from the phone.")
    else:
        lines.append("- No archived requests yet (a new install, or the archive is off): the profile is thin.")
    reps = repeated(entries)[:15]
    if reps:
        lines.append("Requests the owner repeats (times asked, on how many days, when):")
        lines += [f'- "{r["gist"]}" x{r["count"]} on {r["days"]} days, {_when(r)} (latest: "{r["example"]}")'
                  for r in reps]
    else:
        lines.append("- No request has been repeated 3 or more times yet.")
    counts = tool_counts() if tools_used is None else tools_used
    if counts:
        lines.append("Tools used most (from the log): " + ", ".join(f"{n} {c}" for n, c in counts))
    lines.append("Already set up:")
    lines += _setup_state() if setup is None else setup
    return "\n".join(lines)


def instructions() -> str:
    text = SKILL_FILE.read_text(encoding="utf-8").replace("\r\n", "\n")
    text = re.sub(r"\A---\n.*?\n---\n", "", text, flags=re.S)       # the front matter
    return re.sub(r"<!--.*?-->\n?", "", text, flags=re.S).strip()   # the change notice


def jarvis_setup(action: str = "recommend", focus: str = "") -> str:
    if not ENABLED:
        return "JARVIS Setup is turned off (JARVIS_SETUP_ADVISOR=off)."
    action = (action or "recommend").strip().lower()
    if action == "profile":
        return profile()
    if action == "about":
        return ("JARVIS Setup, adapted from Anthropic's Claude Code Setup plugin (Apache 2.0): it looks at how you use "
                "JARVIS and recommends routines, watchers, learnt skills, connections and other automations. It only "
                "recommends; you pick what to set up.")
    focus_note = (f"\n\nThe owner asked about: {focus.strip()}. Give 3-5 recommendations for that only."
                  if focus.strip() else "")
    return f"{HEADER}\n\n{instructions()}\n\n{profile()}{focus_note}"
