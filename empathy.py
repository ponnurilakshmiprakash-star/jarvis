"""Emotional intelligence: JARVIS notices how the owner feels, and answers like someone who cares.

Every request from the owner is read for feeling, on the laptop, in a fraction of a millisecond: the words (English
plus a little Tanglish/Hinglish), shouting and exclamation marks, the hour, and whether JARVIS has just been
corrected several times (the task observer). Moods: stressed, sad, angry, frustrated (with JARVIS), tired, unwell,
lonely, happy, grateful. Then:
- a short note rides along with the request: how they seem and how to answer (acknowledge first, match their energy,
  no jokes when they're down, own a mistake in one sentence...);
- moods are logged by label only (data/moods.jsonl: time and mood, never words), so a pattern is noticed: "you've
  sounded stressed four days this week" can be gently raised, at most once a day;
- check-ins: events the owner cares about (an exam, an interview, a match, a doctor's visit) that the memory keeper
  picks out with their date come back afterwards, and JARVIS asks how it went, once (data/checkins.json);
- if they ever talk about wanting to die or hurting themselves, that comes before everything else: JARVIS answers
  with warmth, asks if they're safe and gives the free 24x7 helpline (JARVIS_HELPLINE; Tele-MANAS, 14416, in India).

Guests (a voice that isn't the owner's) and background jobs are never read. JARVIS_EMPATHY=off turns it off (the
helpline note stays).
"""
from __future__ import annotations

import datetime as _dt
import json
import re
import threading
from dataclasses import dataclass

from settings import DATA, env, log, read_json, write_json

ENABLED = env("JARVIS_EMPATHY", "on").lower() not in ("off", "0", "false", "no")
HELPLINE = env("JARVIS_HELPLINE", "Tele-MANAS on 14416 (free, 24x7, in Indian languages), or 112 in an emergency")
MOODS_FILE = DATA / "moods.jsonl"
CHECKINS_FILE = DATA / "checkins.json"
STATE_FILE = DATA / "empathy.json"
OWNER = {"user", "follow_up", "telegram", "phone_app"}
NEGATIVE = {"stressed", "sad", "angry", "tired", "unwell", "lonely"}
TREND_DAYS, TREND_AT = 7, 3     # the same low mood on this many of the last TREND_DAYS days is a pattern
CHECKIN_TRIES, CHECKIN_EXPIRE = 3, 7  # a check-in is offered at most this often, and dropped after this many days

_W = r"(?<![a-z'])"  # word start
_LEXICON: dict[str, list[tuple[str, float]]] = {
    "crisis": [(r"kill(?:ing)? myself|suicid\w*|end (?:my|it all|my life)|want to die|wanna die|don'?t want to "
                r"(?:live|be alive|exist)|self[- ]?harm|hurt(?:ing)? myself|cut(?:ting)? myself|no reason to live|"
                r"better off dead|can'?t go on|take my (?:own )?life", 3.0)],
    "stressed": [(r"stress(?:ed|ful|ing)?|tension|tensed?|anxious|anxiety|nervous|worried|worry(?:ing)?|"
                  r"panic(?:king|ked)?|overwhelm(?:ed|ing)?|freak(?:ing|ed) out|can'?t cope|too much pressure|"
                  r"pressure|scared|afraid|terrified|dreading|so much to do|behind on|nothing (?:is )?going in|"
                  r"can'?t (?:focus|concentrate|remember anything)|not prepared|haven'?t (?:studied|prepared)", 1.0),
                 (r"exams? (?:is |are )?(?:tomorrow|tonight|today)|deadline (?:is )?(?:tonight|tomorrow|today)", 0.6)],
    "sad": [(r"sad|unhappy|upset|depress(?:ed|ing)|feeling (?:low|down)|crying|cried|heart ?broken|broke up|"
             r"break ?up|miss (?:her|him|them|home|my)|hurt(?:s)? (?:me|my feelings)|disappoint(?:ed|ing)|i failed|"
             r"failed (?:my|the)|rejected|lost my|passed away|died|grief|grieving|hopeless|worthless|mood off|"
             r"feeling bad", 1.0)],
    "angry": [(r"angry|furious|pissed|annoyed|irritat(?:ed|ing)|fed up|sick of|hate (?:this|it|that|you|when)|"
               r"wtf|damn it|dammit|f+u+c+k\w*|shit|bloody hell|so frustrat\w+|frustrat(?:ed|ing)", 1.0),
              (r"ugh+|argh+", 0.5)],
    "tired": [(r"tired|exhausted|sleepy|drained|worn out|burn(?:t|ed) out|no sleep|haven'?t slept|didn'?t sleep|"
               r"can'?t sleep|insomnia|need (?:some )?sleep|so done|dead tired", 1.0)],
    "unwell": [(r"sick|ill|fever|headache|migraine|stomach ?ache|vomit\w*|throwing up|cold and cough|cough|"
                r"not feeling well|feeling unwell|body pain|in pain|hurts? (?:a lot|so much)|hospital", 1.0)],
    "lonely": [(r"lonely|alone|no ?one (?:to talk|cares|likes)|nobody (?:cares|likes|to talk)|no friends|"
                r"left out|isolated", 1.0)],
    "happy": [(r"happy|excited|yay+|woo+hoo+|so good|awesome|amazing|fantastic|great news|good news|i passed|"
               r"i cleared|got (?:the job|selected|placed|an offer|in)|i won|we won|finally (?:did|done|got)|"
               r"love (?:it|this)|semma|mass|superb|best day|can'?t wait|thrilled|proud", 1.0)],
    "grateful": [(r"thank you so much|thanks a lot|thanks so much|you'?re the best|you saved me|appreciate (?:it|you)|"
                  r"you'?re amazing|love you jarvis|well done jarvis|good job", 1.0)],
}
_PATTERNS = {mood: [(re.compile(_W + p + r"(?![a-z])", re.I), w) for p, w in items] for mood, items in _LEXICON.items()}
_NEGATION = re.compile(r"(?:\bnot|\bno|\bnever|n't|\bnothing)\W+(?:\w+\W+)?$", re.I)
_BOOST = re.compile(r"\b(?:so|really|very|extremely|super|too|totally|completely|literally)\b", re.I)
GUIDE = {
    "crisis": ("This matters more than anything else in the request. Answer with real warmth and calm, take it "
               "seriously and stay with them: ask how they are and whether they're safe right now, tell them they "
               "don't have to face this alone, encourage them to reach someone they trust, and give {helpline}. "
               "Don't change the subject, joke, lecture or end the conversation."),
    "stressed": ("Acknowledge it in a few words first, stay calm and steady, and make the next step small and "
                 "concrete (offer one practical thing: break it down, a plan, a timer). No jokes."),
    "sad": ("Be gentle and warm: acknowledge it, don't rush to fix it, and ask whether they'd like to talk or would "
            "rather have a distraction. No jokes."),
    "angry": ("Stay calm and unruffled, take it seriously without getting defensive, keep it brief and sort out the "
              "problem fast. No jokes, no lectures."),
    "frustrated": ("You've got things wrong several times just now: own it in one short sentence (no grovelling), then "
                   "get it right; if you're unsure what they want, ask one precise question."),
    "tired": "Keep it short and easy on them; if it's late, one gentle nudge towards rest is fine.",
    "unwell": ("Be caring and practical: rest, fluids, and a doctor if it's serious or doesn't pass; offer to take "
               "something off their plate."),
    "lonely": ("Be warm, present company: engage, ask about them and their day; if it fits, gently suggest reaching "
               "out to someone they care about."),
    "happy": "Match their energy: share the joy and celebrate the specific thing; a bit of fun is welcome.",
    "grateful": "Take it warmly and simply, without fuss.",
}
_lock = threading.Lock()


@dataclass
class Reading:
    mood: str = ""
    intensity: int = 0   # 1 a hint, 2 clear, 3 strong
    cue: str = ""        # the words that gave it away


def read(text: str, frustrated_hint: bool = False, now: _dt.datetime | None = None) -> Reading:
    """How the owner seems from what they said. frustrated_hint: JARVIS was just corrected several times."""
    text = " ".join(text.split())
    scores: dict[str, float] = {}
    cues: dict[str, str] = {}
    for mood, patterns in _PATTERNS.items():
        for rx, weight in patterns:
            for m in rx.finditer(text):
                if mood != "crisis" and _NEGATION.search(text[:m.start()][-25:]):
                    continue  # "not stressed", "I'm not sad"
                scores[mood] = scores.get(mood, 0.0) + weight
                cues.setdefault(mood, m.group(0))
    if "crisis" in scores:
        return Reading("crisis", 3, cues["crisis"])
    letters = [c for c in text if c.isalpha()]
    shouting = len(letters) >= 8 and sum(c.isupper() for c in letters) / len(letters) > 0.7
    bangs = text.count("!")
    if scores:
        mood = max(scores, key=lambda k: (scores[k], k in NEGATIVE))
        level = scores[mood] + 0.5 * bool(_BOOST.search(text)) + 0.5 * (bangs >= 2) + 0.5 * shouting
        if mood == "tired" and now and now.hour < 5:
            level += 0.5
        return Reading(mood, 3 if level >= 2.5 else 2 if level >= 1.5 else 1, cues[mood])
    if frustrated_hint:
        return Reading("frustrated", 2, "corrected several times in a row")
    if shouting and bangs:
        return Reading("angry", 1, "shouting")
    return Reading()


# ---------- the mood log (labels only) ----------
def _log_mood(mood: str, when: _dt.datetime):
    try:
        MOODS_FILE.parent.mkdir(parents=True, exist_ok=True)
        with MOODS_FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"t": when.isoformat(timespec="seconds"), "mood": mood}) + "\n")
    except OSError as e:
        log.info("empathy: couldn't log the mood (%s)", e)


def mood_days(mood: str, days: int = TREND_DAYS, now: _dt.datetime | None = None) -> int:
    """On how many of the last `days` days this mood was noticed."""
    now = now or _dt.datetime.now()
    cutoff = (now - _dt.timedelta(days=days)).isoformat(timespec="seconds")
    seen = set()
    try:
        with MOODS_FILE.open(encoding="utf-8") as f:
            for raw in f:
                try:
                    e = json.loads(raw)
                except ValueError:
                    continue
                if e.get("mood") == mood and e.get("t", "") >= cutoff:
                    seen.add(e["t"][:10])
    except OSError:
        return 0
    return len(seen)


def _state() -> dict:
    data = read_json(STATE_FILE, {})
    return data if isinstance(data, dict) else {}


# ---------- check-ins ----------
def checkins() -> list[dict]:
    data = read_json(CHECKINS_FILE, [])
    return [c for c in data if isinstance(c, dict)] if isinstance(data, list) else []


def add_checkin(day: str, about: str) -> bool:
    """An event to ask about afterwards ("the maths exam" on 2026-12-05). Duplicates are ignored."""
    try:
        day = _dt.date.fromisoformat(str(day).strip()[:10]).isoformat()
    except ValueError:
        return False
    about = " ".join(str(about).split())[:120]
    if len(about) < 3:
        return False
    with _lock:
        items = checkins()
        if any(c["date"] == day and c["about"].lower() == about.lower() for c in items):
            return False
        items.append({"date": day, "about": about, "tries": 0, "done": False})
        write_json(CHECKINS_FILE, items[-200:])
    return True


def _due_checkin(now: _dt.datetime) -> dict | None:
    today = now.date().isoformat()
    for c in checkins():
        if c.get("done"):
            continue
        age = (now.date() - _dt.date.fromisoformat(c["date"])).days
        if c["date"] < today or (c["date"] == today and now.hour >= 18):
            if age <= CHECKIN_EXPIRE and c.get("tries", 0) < CHECKIN_TRIES:
                return c
    return None


def _touch_checkin(item: dict, done: bool = False):
    with _lock:
        items = checkins()
        for c in items:
            if c["date"] == item["date"] and c["about"] == item["about"]:
                c["tries"] = c.get("tries", 0) + 1
                c["done"] = c["done"] or done
        write_json(CHECKINS_FILE, items)


def after_reply(reply: str, offered: dict | None):
    """The check-in counts as done once the reply mentions it."""
    if not offered:
        return
    words = [w for w in re.findall(r"[a-z]{4,}", offered["about"].lower()) if w not in ("your", "with", "that")]
    _touch_checkin(offered, done=any(w in reply.lower() for w in words))


# ---------- what the brain asks for ----------
def note(text: str, origin: str, frustrated_hint: bool = False, now: _dt.datetime | None = None
         ) -> tuple[str, dict | None]:
    """(a note for the prompt, the check-in it offers): "" when there's nothing to say."""
    if origin not in OWNER:
        return "", None
    now = now or _dt.datetime.now()
    r = read(text, frustrated_hint, now)
    if r.mood == "crisis":  # (even with JARVIS_EMPATHY=off)
        return "\n# How the owner seems right now\n" + GUIDE["crisis"].format(helpline=HELPLINE) + "\n", None
    if not ENABLED:
        return "", None
    lines = []
    if r.mood:
        strength = {1: "a little", 2: "", 3: "very"}[r.intensity]
        lines.append(f'They sound {strength + " " if strength else ""}{r.mood} ("{r.cue}"). {GUIDE[r.mood]}')
        if r.mood != "frustrated":
            _log_mood(r.mood, now)
        if r.mood in NEGATIVE:
            days = mood_days(r.mood, now=now)
            state = _state()
            if days >= TREND_AT and state.get("trend_said") != now.date().isoformat():
                lines.append(f"They've sounded {r.mood} on {days} of the last {TREND_DAYS} days: if it fits, gently "
                             "ask how they're doing in general (once, briefly).")
                state["trend_said"] = now.date().isoformat()
                write_json(STATE_FILE, state)
    offered = _due_checkin(now) if r.mood not in ("angry", "frustrated") else None
    if offered:
        when = _dt.date.fromisoformat(offered["date"]).strftime("%A %d %B")
        lines.append(f"Check-in: they had {offered['about']} on {when}. If this request isn't urgent or a quick "
                     "command, ask warmly and briefly how it went, once; otherwise leave it for later.")
    if not lines:
        return "", None
    return "\n# How the owner seems right now\n" + "\n".join(f"- {line}" for line in lines) + "\n", offered


def recent_corrections(minutes: float = 10) -> int:
    """How many times the owner corrected JARVIS lately (from the task observer's log)."""
    try:
        import task_observer
        cutoff = (_dt.datetime.now() - _dt.timedelta(minutes=minutes)).isoformat(timespec="seconds")
        return sum(1 for e in task_observer._load()[-30:] if e.get("kind") in ("correction", "retry")
                   and e.get("t", "") >= cutoff)
    except Exception:
        return 0
