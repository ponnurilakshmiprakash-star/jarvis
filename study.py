"""Study tutor: flashcards from notes, PDFs, slides, lecture recordings or a topic, quizzed out loud with spaced
repetition (an SM-2 style schedule: cards you know come back after days, then weeks; ones you miss come back in
minutes), with progress and weak-topic reports. Cards live in data/study.json, and each deck is also saved as a
readable Markdown file in Documents\\JARVIS Notes."""
from __future__ import annotations

import datetime as _dt
import json
import math
import re
import shutil
import threading
from pathlib import Path

from settings import DATA, env, log, notes_dir, read_json, write_json

FILE = DATA / "study.json"
NEW_PER_DAY = int(env("JARVIS_STUDY_NEW_PER_DAY", "20") or 20)
PART = 50_000  # characters of material per request for cards
GRADES = {"again": 1, "hard": 3, "good": 4, "easy": 5}
_lock = threading.Lock()
_session: dict = {}  # the quiz in progress: deck, right, wrong

CARDS_PROMPT = """Make {count} flashcards for studying {what}. Cover the most important, examinable ideas: definitions, key facts, formulas, causes and effects, comparisons, steps of processes, dates and names. Every question must make sense on its own (never "according to the text"), be answerable in a sentence, and work when asked out loud. Answers: short (under 25 words), precise and correct.{avoid}
Reply with JSON only: a list of objects {{"q": "question", "a": "answer", "topic": "2-4 word topic"}}.{material}"""


def _now() -> _dt.datetime:
    return _dt.datetime.now()


def _load() -> dict:
    data = read_json(FILE, {})
    data.setdefault("cards", [])
    data.setdefault("next_id", 1)
    data.setdefault("days", [])
    return data


def _save(data: dict):
    write_json(FILE, data)


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _deck_match(data: dict, deck: str) -> str | None:
    """The existing deck the user means ('biology' finds 'Biology chapter 3')."""
    names = list(dict.fromkeys(c["deck"] for c in data["cards"]))
    if not deck:
        return None
    low = _norm(deck)
    for n in names:
        if _norm(n) == low:
            return n
    hits = [n for n in names if low in _norm(n) or all(w in _norm(n) for w in low.split())]
    return hits[-1] if hits else None


# ---------------------------------------------------------------------------------------------------------------
# Making cards
# ---------------------------------------------------------------------------------------------------------------
def _pages(text: str, pages: str) -> str:
    """Keep only the [page N] sections in a range like '10-25' or '3,5,7-9'."""
    wanted: set[int] = set()
    for part in re.findall(r"\d+\s*-\s*\d+|\d+", pages or ""):
        if "-" in part:
            a, b = (int(x) for x in part.split("-"))
            wanted.update(range(min(a, b), max(a, b) + 1))
        else:
            wanted.add(int(part))
    if not wanted:
        return text
    chunks = re.split(r"(?=\[(?:page|slide) \d+\])", text)
    kept = [c for c in chunks if (m := re.match(r"\[(?:page|slide) (\d+)\]", c)) and int(m.group(1)) in wanted]
    return "\n\n".join(kept) or text


def _material(source: str, pages: str = "") -> tuple[str, str, str]:
    """(text, description, default deck name). Empty text means 'a topic, from the model's own knowledge'."""
    import tools
    src = (source or "").strip().strip('"')
    p = tools._resolve(src) if src else None
    if p and p.is_file():
        if p.suffix.lower() in (".pdf", ".docx", ".pptx"):
            text = tools._document_text(p)
        else:
            text = p.read_text(encoding="utf-8", errors="replace")
        text = _pages(text, pages)
        return text, f"the document \"{p.name}\"" + (f" (pages {pages})" if pages else ""), p.stem
    if re.search(r"\b(lecture|recording|class|meeting|lesson)\b", src, re.I):
        import recorder
        entries = recorder._index()
        words = [w for w in _norm(re.sub(r"\b(my|the|last|latest|lecture|recording|class|meeting|lesson|today'?s?|"
                                         r"yesterday'?s?|from|of|on)\b", " ", src, flags=re.I)).split()]
        if words:
            entries = [e for e in entries if any(w in _norm(e["title"]) for w in words)] or entries
        if not entries:
            raise ValueError("there are no lecture recordings yet")
        e = entries[-1]
        text = Path(e["notes"]).read_text(encoding="utf-8", errors="replace") if Path(e["notes"]).exists() else ""
        if not text:
            segs = read_json(recorder.DIR / f"{e['id']}.json", [])
            text = "\n".join(t for _, t in segs)
        return text, f"the recorded lecture \"{e['title']}\"", e["title"]
    if p and (p.suffix or "\\" in src or "/" in src) and not p.exists():
        raise ValueError(f"there's no file at {p}")
    return "", f"the topic: {src}", src.title()[:60]


def _parse_cards(reply: str) -> list[dict]:
    m = re.search(r"\[.*\]", reply, re.S)
    if not m:
        return []
    try:
        items = json.loads(m.group(0))
    except ValueError:
        items = []
        for obj in re.findall(r"\{[^{}]*\}", m.group(0)):
            try:
                items.append(json.loads(obj))
            except ValueError:
                continue
    cards = []
    for it in items:
        if isinstance(it, dict) and str(it.get("q", "")).strip() and str(it.get("a", "")).strip():
            cards.append({"q": str(it["q"]).strip(), "a": str(it["a"]).strip(),
                          "topic": str(it.get("topic") or "general").strip()[:40]})
    return cards


def make(source: str, deck: str = "", count: int = 15, pages: str = "") -> str:
    import brain
    count = max(3, min(int(count or 15), 60))
    try:
        text, what, default_deck = _material(source, pages)
    except Exception as e:
        return f"Couldn't get the material: {e}"
    if text and len(re.sub(r"\s", "", text)) < 200:
        return "That material has almost no text to make flashcards from (a scanned PDF needs reading off the screen)."
    data = _load()
    deck = _deck_match(data, deck) or (deck.strip() or default_deck or "Flashcards")[:60]
    existing = {_norm(c["q"]) for c in data["cards"] if c["deck"] == deck}
    parts = [text[i:i + PART] for i in range(0, len(text), PART)][:5] if text else [""]
    per = math.ceil(count / len(parts))
    new: list[dict] = []
    for i, part in enumerate(parts):
        avoid = ""
        if existing or new:
            sample = [c["q"] for c in data["cards"] if c["deck"] == deck][-25:] + [c["q"] for c in new][-25:]
            avoid = " Don't repeat these existing questions:\n- " + "\n- ".join(sample)
        material = (f"\n\nMaterial ({what}{f', part {i + 1} of {len(parts)}' if len(parts) > 1 else ''}):\n{part}"
                    if part else "\nUse well-established knowledge at the level of a university course; be accurate.")
        try:
            reply = brain.complete(CARDS_PROMPT.format(count=per, what=what, avoid=avoid, material=material),
                                   max_tokens=6000, timeout=180)
        except Exception as e:
            log.warning("study: making cards failed: %s", e)
            if not new:
                return f"Couldn't make flashcards right now (no AI model answered: {type(e).__name__})."
            break
        for c in _parse_cards(reply):
            if _norm(c["q"]) not in existing:
                existing.add(_norm(c["q"]))
                new.append(c)
    new = new[:count]
    if not new:
        return "The AI didn't produce usable flashcards; try again or name a narrower topic."
    now = _now().isoformat(timespec="seconds")
    with _lock:
        data = _load()
        for c in new:
            data["cards"].append({"id": data["next_id"], "deck": deck, "q": c["q"], "a": c["a"], "topic": c["topic"],
                                  "ease": 2.5, "interval": 0.0, "reps": 0, "reviews": 0, "lapses": 0, "due": now,
                                  "created": now, "last": ""})
            data["next_id"] += 1
        _save(data)
    path = _export(deck)
    topics = list(dict.fromkeys(c["topic"] for c in new))[:6]
    return (f"Made {len(new)} flashcards in deck \"{deck}\" from {what}, on: {', '.join(topics)}. A readable copy is "
            f"in Documents\\JARVIS Notes\\{path.name}. Offer to quiz them now.")


def _export(deck: str) -> Path:
    data = _load()
    cards = [c for c in data["cards"] if c["deck"] == deck]
    lines = [f"# Flashcards: {deck}", "", f"*{len(cards)} cards · made by JARVIS · say \"quiz me on {deck}\"*", ""]
    for topic in dict.fromkeys(c["topic"] for c in cards):
        lines.append(f"## {topic}")
        for c in cards:
            if c["topic"] == topic:
                lines.append(f"- **Q:** {c['q']}\n  **A:** {c['a']}")
        lines.append("")
    safe = re.sub(r'[<>:"/\\|?*]', "", deck).strip() or "Flashcards"
    path = notes_dir() / f"Flashcards - {safe}.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


# ---------------------------------------------------------------------------------------------------------------
# Quizzing (spaced repetition)
# ---------------------------------------------------------------------------------------------------------------
def _due_cards(data: dict, deck: str | None) -> list[dict]:
    now = _now().isoformat(timespec="seconds")
    today = _now().date().isoformat()
    cards = [c for c in data["cards"] if deck is None or c["deck"] == deck]
    review = sorted((c for c in cards if c["reviews"] and c["due"] <= now), key=lambda c: c["due"])
    new_today = sum(1 for c in data["cards"] if c.get("first", "")[:10] == today)
    fresh = [c for c in cards if not c["reviews"]][:max(0, NEW_PER_DAY - new_today)]
    return review + fresh


def _ask(card: dict, left: int) -> str:
    return (f"Card {card['id']} ({left} due, deck \"{card['deck']}\", topic {card['topic']}). Ask the user: "
            f"{card['q']}\n(The answer, kept hidden until they've replied: {card['a']})\nWhen they answer, judge "
            "it fairly (the right idea is enough; wording can differ), say whether it's right and give the answer "
            "briefly, then call study with action 'grade', this card_id and grade 'again' (wrong or didn't know), "
            "'hard' (partly right or struggled), 'good' (right) or 'easy' (instant and perfect). If they say 'skip' "
            "or 'I don't know', grade 'again'. Grading gives the next card.")


def quiz(deck: str = "") -> str:
    data = _load()
    name = _deck_match(data, deck) if deck else None
    if deck and not name:
        decks = sorted({c["deck"] for c in data["cards"]})
        return f"There's no deck called \"{deck}\". Decks: {', '.join(decks) or 'none yet'}."
    if not data["cards"]:
        return "There are no flashcards yet. Offer to make some from their notes, a PDF, a lecture or a topic."
    due = _due_cards(data, name)
    _session.clear()
    _session.update(deck=name, right=0, wrong=0, started=_now().isoformat())
    if not due:
        upcoming = sorted(c["due"] for c in data["cards"] if name is None or c["deck"] == name)
        nxt = _dt.datetime.fromisoformat(upcoming[0]).strftime("%a %d %b at %H:%M") if upcoming else "later"
        weak = _weak(data, name)
        return (f"Nothing is due{f' in {name}' if name else ''}: the next review is {nxt}."
                + (f" Weak topics worth extra practice: {weak}." if weak else " Well done."))
    return _ask(due[0], len(due))


def _schedule(card: dict, grade: str):
    q = GRADES[grade]
    now = _now()
    if not card["reviews"]:
        card["first"] = now.isoformat(timespec="seconds")
    card["reviews"] += 1
    if q < 3:
        card["lapses"] += 1
        card["reps"] = 0
        card["interval"] = 0.0
        due = now + _dt.timedelta(minutes=10)
    else:
        card["reps"] += 1
        if card["reps"] == 1:
            days = 1.0 if q < 5 else 3.0
        elif card["reps"] == 2:
            days = 3.0 if q < 5 else 6.0
        else:
            days = card["interval"] * (1.2 if q == 3 else card["ease"] * (1.3 if q == 5 else 1.0))
        card["interval"] = round(max(days, 1.0), 1)
        due = now + _dt.timedelta(days=card["interval"])
    card["ease"] = round(max(1.3, card["ease"] + 0.1 - (5 - q) * (0.08 + (5 - q) * 0.02)), 2)
    card["due"] = due.isoformat(timespec="seconds")
    card["last"] = now.isoformat(timespec="seconds")


def _when(card: dict) -> str:
    if card["interval"] < 1:
        return "in 10 minutes"
    d = card["interval"]
    return f"in {d:g} day{'s' * (d != 1)}" if d < 30 else f"in about {round(d / 30)} month{'s' * (d >= 45)}"


def grade(card_id: int, grade: str) -> str:
    grade = (grade or "").lower().strip()
    if grade not in GRADES:
        return "grade must be again, hard, good or easy."
    with _lock:
        data = _load()
        card = next((c for c in data["cards"] if c["id"] == int(card_id)), None)
        if not card:
            return f"There's no card {card_id}."
        _schedule(card, grade)
        today = _now().date().isoformat()
        if today not in data["days"]:
            data["days"] = (data["days"] + [today])[-400:]
        _save(data)
    _session.setdefault("right", 0)
    _session.setdefault("wrong", 0)
    _session["right" if GRADES[grade] >= 3 else "wrong"] += 1
    done = _session["right"] + _session["wrong"]
    head = f"Card {card['id']} graded {grade}: back {_when(card)}. This session: {_session['right']}/{done} right."
    due = _due_cards(data, _session.get("deck"))  # the card just graded is due later (a missed one: in 10 minutes)
    if not due:
        weak = _weak(data, _session.get("deck"))
        return (head + " No more cards due: the session is done. Congratulate them briefly"
                + (f" and mention the weak topics: {weak}." if weak else "."))
    return head + "\nNext:\n" + _ask(due[0], len(due))


def _weak(data: dict, deck: str | None) -> str:
    stats: dict[str, list[int]] = {}
    for c in data["cards"]:
        if (deck is None or c["deck"] == deck) and c["reviews"]:
            s = stats.setdefault(c["topic"], [0, 0])
            s[0] += c["lapses"]
            s[1] += c["reviews"]
    weak = sorted(((lap / rev, t) for t, (lap, rev) in stats.items() if rev >= 2 and lap / rev >= 0.3), reverse=True)
    return ", ".join(f"{t} ({round(r * 100)}% missed)" for r, t in weak[:3])


def _streak(days: list[str]) -> int:
    have = set(days)
    d = _now().date()
    if d.isoformat() not in have:
        d -= _dt.timedelta(days=1)
    n = 0
    while d.isoformat() in have:
        n += 1
        d -= _dt.timedelta(days=1)
    return n


def stats(deck: str = "") -> str:
    data = _load()
    if not data["cards"]:
        return "No flashcards yet."
    name = _deck_match(data, deck) if deck else None
    now = _now().isoformat(timespec="seconds")
    end = _now().replace(hour=23, minute=59).isoformat(timespec="seconds")
    lines = []
    for d in sorted({c["deck"] for c in data["cards"]} if not name else {name}):
        cards = [c for c in data["cards"] if c["deck"] == d]
        due = sum(1 for c in cards if c["reviews"] and c["due"] <= now)
        today = sum(1 for c in cards if c["reviews"] and now < c["due"] <= end)
        new = sum(1 for c in cards if not c["reviews"])
        mastered = sum(1 for c in cards if c["interval"] >= 21)
        learning = len(cards) - new - mastered
        lines.append(f"- {d}: {len(cards)} cards; {due} due now, {today} more later today, {new} new; "
                     f"{learning} learning, {mastered} mastered (3+ weeks)")
    weak = _weak(data, name)
    streak = _streak(data["days"])
    s = _session
    session = (f" This session: {s['right']}/{s['right'] + s['wrong']} right."
               if s.get("right", 0) + s.get("wrong", 0) else "")
    return ("Flashcards:\n" + "\n".join(lines) + f"\nStudy streak: {streak} day{'s' * (streak != 1)}."
            + (f" Weak topics: {weak}." if weak else "") + session)


def delete(deck: str) -> str:
    with _lock:
        data = _load()
        name = _deck_match(data, deck)
        if not name:
            return f"There's no deck called \"{deck}\"."
        if FILE.exists():
            shutil.copy2(FILE, FILE.with_suffix(".json.bak"))
        n = sum(1 for c in data["cards"] if c["deck"] == name)
        data["cards"] = [c for c in data["cards"] if c["deck"] != name]
        _save(data)
    return f"Deleted the deck \"{name}\" ({n} cards). A backup of the previous cards is in data\\study.json.bak."


def study(action: str = "quiz", source: str = "", deck: str = "", count: int = 15, pages: str = "",
          card_id: int = 0, grade_: str = "") -> str:
    if action == "make":
        if not source and not deck:
            return "Say what to make flashcards from: a file, 'my last lecture', or a topic."
        return make(source or deck, deck if source else "", count, pages)
    if action == "grade":
        return grade(card_id, grade_)
    if action == "stats":
        return stats(deck)
    if action == "delete":
        return delete(deck)
    return quiz(deck)
