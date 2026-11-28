"""Sales and marketing help: a content writer, a small leads tracker (CRM) with follow-up reminders, and market
research in the background.

  "write an Instagram caption for our new cold coffee"      content (post, caption, ad, product, email, blog,
  "write 3 ad versions for the tuition classes"              script, slogans, hashtags, plan)
  "our business is Sri Sai Tiffins, home food for students"  brand profile, so everything sounds like you
  "research the market for handmade candles in Chennai"      a background report (sources, competitors, prices)
  "add a lead: Ravi from Green Mart, 98..., wants 50 boxes"  leads: add, update, note, list, due, summary...
  "follow up with Ravi on Friday", "who do I need to follow up with?", "draft a follow-up to Ravi"

Everything is kept on this laptop: the brand profile in data/marketing.json, leads in data/crm.json, and written
content as Markdown in Documents\\JARVIS Marketing. When you ask for writing, your request, the brand profile and
(for a follow-up draft) that lead's notes go to the AI that writes it. JARVIS never sends anything to a lead by
itself: drafts are for you to send, or to ask JARVIS to send like any other message.
"""
from __future__ import annotations

import datetime as _dt
import re
import threading
import time
from typing import Callable

from settings import DATA, documents_dir, env, log, read_json, write_json

BRAND_FILE = DATA / "marketing.json"
CRM_FILE = DATA / "crm.json"
STATUSES = ["new", "contacted", "interested", "proposal", "won", "lost"]
OPEN = {"new", "contacted", "interested", "proposal"}
CURRENCY = env("JARVIS_CURRENCY_SYMBOL", "₹")
NOTIFY: Callable[[str], None] = lambda text: log.info("crm: %s", text)   # set by the app
_lock = threading.RLock()
_started = False

KINDS = {
    "post": "a social media post (hook in the first line, short paragraphs, a clear call to action, a few relevant "
            "hashtags at the end)",
    "caption": "short Instagram/Facebook captions (2-4 lines each, emoji where natural, hashtags at the end)",
    "ad": "ad copy variations (headline under 40 characters, primary text under 125 characters, call-to-action "
          "button text), each taking a different angle (benefit, urgency, social proof, problem-solution)",
    "product": "a product description (a vivid opening line, key benefits as bullets, specs or details, a closing "
               "call to action), suitable for a website, Amazon/Flipkart/Meesho listing or WhatsApp catalogue",
    "email": "an email campaign (subject line + preview text + body for each email; friendly, scannable, one clear "
             "call to action each)",
    "whatsapp": "WhatsApp broadcast messages (short, personal, one call to action, no spammy capitals)",
    "blog": "a blog article with an SEO title, meta description, headings and a conclusion with a call to action",
    "script": "a short video script (Reels/Shorts/YouTube: a hook in the first 3 seconds, scenes with on-screen text "
              "and voice-over, a call to action at the end; about 30-60 seconds unless asked otherwise)",
    "slogan": "slogans/taglines (short, memorable, different styles)",
    "hashtags": "hashtag sets (mix of broad, niche and local tags, grouped by theme)",
    "plan": "a content calendar (a table: day, platform, format, topic/hook, call to action) plus posting tips",
    "pitch": "a sales pitch (an elevator pitch, a cold message for WhatsApp/LinkedIn/email, and answers to the three "
             "most likely objections)",
}
SYSTEM = ("You are a sharp, practical marketing copywriter for a small business or creator, often in India. Write "
          "ready-to-use copy in plain, natural language that fits the platform. Be specific and concrete (use the "
          "product details given), avoid clichés, exaggerated or false claims, fake reviews, fake scarcity and "
          "anything misleading. Match the brand's tone. Use the requested language (Telugu, Hindi or English, or a "
          "natural mix if asked). Output only the content, formatted in Markdown, with numbered versions when more "
          "than one is asked for.")
DRAFT_SYSTEM = ("You write short, warm, professional follow-up messages from a small business owner to a lead. "
                "Use the notes to be specific. One clear next step. No pressure tactics, no false claims. "
                "Output only the message.")


# ---------------------------------------------------------------- brand profile
def _brand() -> dict:
    return read_json(BRAND_FILE, {})


def _brand_text(b: dict) -> str:
    keys = [("name", "Business"), ("what", "What it sells/does"), ("audience", "Audience"), ("tone", "Tone"),
            ("place", "Location"), ("offer", "Current offer"), ("contact", "Contact / link"), ("language", "Language")]
    return "\n".join(f"{label}: {b[k]}" for k, label in keys if b.get(k))


def brand(name: str = "", what: str = "", audience: str = "", tone: str = "", place: str = "", offer: str = "",
          contact: str = "", language: str = "", clear: bool = False) -> str:
    with _lock:
        b = {} if clear else _brand()
        for k, v in (("name", name), ("what", what), ("audience", audience), ("tone", tone), ("place", place),
                     ("offer", offer), ("contact", contact), ("language", language)):
            if v:
                b[k] = v.strip()
        if clear or any((name, what, audience, tone, place, offer, contact, language)):
            BRAND_FILE.parent.mkdir(parents=True, exist_ok=True)
            write_json(BRAND_FILE, b)
    if not b:
        return ("No brand profile yet. Tell me the business name, what it sells, who it's for and the tone "
                "(e.g. 'our business is Sri Sai Tiffins, home-style tiffins for students in Guntur, friendly tone').")
    return "Brand profile:\n" + _brand_text(b)


# ---------------------------------------------------------------- content writer
def _folder():
    d = documents_dir() / "JARVIS Marketing"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _slug(text: str, n: int = 50) -> str:
    return re.sub(r"[^A-Za-z0-9]+", " ", text).strip()[:n].strip() or "content"


def write_content(kind: str = "post", topic: str = "", platform: str = "", audience: str = "", tone: str = "",
                  language: str = "", count: int = 0, details: str = "") -> str:
    kind = (kind or "post").lower().strip()
    kind = {"captions": "caption", "ads": "ad", "ad copy": "ad", "description": "product", "emails": "email",
            "campaign": "email", "article": "blog", "video": "script", "reel": "script", "short": "script",
            "tagline": "slogan", "slogans": "slogan", "calendar": "plan", "content plan": "plan",
            "message": "whatsapp", "broadcast": "whatsapp", "sales pitch": "pitch"}.get(kind, kind)
    if kind not in KINDS:
        return f"I can write: {', '.join(KINDS)}."
    if not (topic or details):
        return "What is it about? (The product, offer or topic.)"
    count = int(count or 0) or {"caption": 3, "ad": 3, "slogan": 10, "hashtags": 3, "whatsapp": 3, "email": 3}.get(
        kind, 1)
    b = _brand()
    ask = [f"Write {KINDS[kind]}.", f"Topic / product: {topic}" if topic else "",
           f"Platform: {platform}" if platform else "", f"Audience: {audience}" if audience else "",
           f"Tone: {tone}" if tone else "", f"Language: {language}" if language else "",
           f"How many versions/items: {count}" if count > 1 else "", f"Details: {details}" if details else "",
           ("Brand profile:\n" + _brand_text(b)) if b else ""]
    if kind == "plan" and not re.search(r"\d+\s*(?:day|week)", f"{topic} {details}", re.I):
        ask.append("Cover the next 7 days.")
    import brain
    try:
        text = brain.complete("\n".join(a for a in ask if a), SYSTEM, max_tokens=3000, timeout=90)
    except Exception as e:
        return f"I couldn't write that right now ({type(e).__name__})."
    path = _folder() / f"{time.strftime('%Y-%m-%d %H%M')} {kind} - {_slug(topic or details)}.md"
    path.write_text(f"# {kind.title()}: {topic or details}\n\n{text}\n", encoding="utf-8")
    shown = text if len(text) <= 3500 else text[:3500] + "\n…(the rest is in the file)"
    return f"{shown}\n\n(Saved to Documents\\JARVIS Marketing\\{path.name}. Ask me to change anything.)"


# ---------------------------------------------------------------- market research (a background job)
def research(topic: str, place: str = "") -> str:
    import background
    if not topic:
        return "What market should I research? (A product or business idea, and where.)"
    if background.JOBS is None:
        return "Background jobs aren't running in this session."
    where = place or _brand().get("place", "")
    task = (f"Market research for: {topic}{' in ' + where if where else ''}. Search the web and read several "
            "current sources. Report, with the source link after each fact: (1) who the customers are and what they "
            "want; (2) market size or demand signals if available; (3) the main competitors (names, what they "
            "offer, prices); (4) typical prices and margins; (5) where and how competitors sell and market "
            "(platforms, offers); (6) gaps and opportunities; (7) risks, rules or licences to know; (8) five "
            "concrete next steps for a small business with little budget. Say clearly where information is "
            "uncertain or old. No invented numbers.")
    return background.JOBS.start(task)


# ---------------------------------------------------------------- the marketing tool
def marketing(action: str = "write", kind: str = "post", topic: str = "", platform: str = "", audience: str = "",
              tone: str = "", language: str = "", count: int = 0, details: str = "", name: str = "",
              what: str = "", place: str = "", offer: str = "", contact: str = "") -> str:
    action = (action or "write").lower().strip()
    if action == "write":
        return write_content(kind, topic, platform, audience, tone, language, count, details)
    if action == "brand":
        return brand(name, what, audience, tone, place, offer, contact, language)
    if action == "brand_clear":
        return brand(clear=True)
    if action == "research":
        return research(topic or details, place)
    if action == "folder":
        import os
        os.startfile(_folder())
        return "Opened the JARVIS Marketing folder."
    return f"Unknown marketing action '{action}'."


# ---------------------------------------------------------------- leads (a small CRM)
def _crm() -> dict:
    d = read_json(CRM_FILE, {})
    d.setdefault("next", 1)
    d.setdefault("leads", [])
    return d


def _save_crm(d: dict):
    CRM_FILE.parent.mkdir(parents=True, exist_ok=True)
    write_json(CRM_FILE, d)


def _money(x: float) -> str:
    return f"{CURRENCY}{x:,.0f}"


def _due_text(lead: dict) -> str:
    if not lead.get("follow_up"):
        return ""
    import deadlines
    due = _dt.datetime.fromisoformat(lead["follow_up"])
    return deadlines._when(due, bool(due.hour or due.minute))


def _line(lead: dict) -> str:
    bits = [f"#{lead['id']} {lead['name']}"]
    if lead.get("company"):
        bits[0] += f" ({lead['company']})"
    bits.append(lead["status"])
    if lead.get("value"):
        bits.append(_money(lead["value"]))
    if lead.get("follow_up"):
        bits.append("follow up " + _due_text(lead))
    if lead.get("notes"):
        bits.append("last note: " + lead["notes"][-1]["text"][:70])
    return " · ".join(bits)


def _find(d: dict, which: str) -> dict | None:
    w = (which or "").strip().lower()
    if not w:
        return None
    m = re.fullmatch(r"#?\s*(\d+)", w)
    if m:
        return next((x for x in d["leads"] if x["id"] == int(m.group(1))), None)
    hits = [x for x in d["leads"] if w in x["name"].lower() or w in (x.get("company") or "").lower()
            or w in (x.get("contact") or "").lower()]
    open_hits = [x for x in hits if x["status"] in OPEN]
    return (open_hits or hits or [None])[-1]


def _when_from(text: str) -> str | None:
    """'friday', 'tomorrow 5pm', 'in 3 days', '12 Dec' -> '2026-12-12T00:00' (midnight = no time given)."""
    import deadlines
    low = (text or "").strip().lower()
    m = re.match(r"(today|tonight|tomorrow)\b\s*(?:at\s+)?(.*)$", low)
    if m and m.group(2):
        day = deadlines._parse_due(m.group(1))
        clock = deadlines._parse_due(m.group(2))
        due = day.replace(hour=clock.hour, minute=clock.minute) if day and clock else day
    else:
        due = deadlines._parse_due(text)
    return due.isoformat(timespec="minutes") if due else None


def leads(action: str = "list", which: str = "", name: str = "", company: str = "", contact: str = "",
          source: str = "", status: str = "", value: float = 0, note: str = "", follow_up: str = "") -> str:
    action = (action or "list").lower().strip()
    with _lock:
        d = _crm()
        if action == "add":
            if not name:
                return "What's the lead's name?"
            if status and status.lower() not in STATUSES:
                return f"Status must be one of: {', '.join(STATUSES)}."
            now = time.strftime("%Y-%m-%d %H:%M")
            lead = {"id": d["next"], "name": name.strip(), "company": company.strip(), "contact": contact.strip(),
                    "source": source.strip(), "status": (status or "new").lower(), "value": float(value or 0),
                    "notes": [{"t": now, "text": note.strip()}] if note else [], "created": now, "updated": now}
            if follow_up:
                lead["follow_up"] = _when_from(follow_up)
                if not lead["follow_up"]:
                    return f"I couldn't understand the follow-up date '{follow_up}'."
            d["next"] += 1
            d["leads"].append(lead)
            _save_crm(d)
            return f"Added lead {_line(lead)}."
        if action in ("update", "note", "remove", "show", "draft_followup"):
            lead = _find(d, which or name)
            if not lead:
                return "No lead matches that. Say 'list my leads' to see them."
            if action == "show":
                notes = "\n".join(f"  {n['t']}: {n['text']}" for n in lead.get("notes", [])[-10:])
                info = [f"contact {lead['contact']}" if lead.get("contact") else "",
                        f"source {lead['source']}" if lead.get("source") else "", f"added {lead['created']}"]
                return _line(lead) + "\n" + ", ".join(i for i in info if i) + (f"\nNotes:\n{notes}" if notes else "")
            if action == "remove":
                d["leads"].remove(lead)
                _save_crm(d)
                return f"Removed lead #{lead['id']} {lead['name']}."
            if action == "draft_followup":
                return _draft(lead, note)
            changed = []
            if status:
                if status.lower() not in STATUSES:
                    return f"Status must be one of: {', '.join(STATUSES)}."
                lead["status"] = status.lower()
                changed.append(f"status {lead['status']}")
                if lead["status"] in ("won", "lost"):
                    lead.pop("follow_up", None)
            for key, val in (("company", company), ("contact", contact), ("source", source)):
                if val:
                    lead[key] = val.strip()
                    changed.append(key)
            if value:
                lead["value"] = float(value)
                changed.append(f"value {_money(lead['value'])}")
            if follow_up:
                if follow_up.strip().lower() in ("none", "no", "clear", "cancel"):
                    lead.pop("follow_up", None)
                    changed.append("follow-up cleared")
                else:
                    when = _when_from(follow_up)
                    if not when:
                        return f"I couldn't understand the follow-up date '{follow_up}'."
                    lead["follow_up"] = when
                    lead.pop("reminded", None)
                    changed.append("follow up " + _due_text(lead))
            if note:
                lead.setdefault("notes", []).append({"t": time.strftime("%Y-%m-%d %H:%M"), "text": note.strip()})
                changed.append("note added")
            if not changed:
                return "What should I change? (status, value, note, follow-up date, contact...)"
            lead["updated"] = time.strftime("%Y-%m-%d %H:%M")
            _save_crm(d)
            return f"Updated #{lead['id']} {lead['name']}: {', '.join(changed)}."
    if action == "due":
        due = _due(d)
        if not due:
            return "No follow-ups are due."
        return "Follow-ups due:\n" + "\n".join(_line(x) for x in due)
    if action == "summary":
        counts = {s: 0 for s in STATUSES}
        for x in d["leads"]:
            counts[x["status"]] = counts.get(x["status"], 0) + 1
        open_value = sum(x.get("value", 0) for x in d["leads"] if x["status"] in OPEN)
        month = time.strftime("%Y-%m")
        won = [x for x in d["leads"] if x["status"] == "won" and x.get("updated", "").startswith(month)]
        closed = counts["won"] + counts["lost"]
        rate = f", win rate {counts['won'] / closed * 100:.0f}%" if closed else ""
        return ("Pipeline: " + ", ".join(f"{counts[s]} {s}" for s in STATUSES if counts[s]) +
                f" ({len(d['leads'])} leads). Open deals worth {_money(open_value)}; won this month: {len(won)} "
                f"({_money(sum(x.get('value', 0) for x in won))}){rate}. {len(_due(d))} follow-up(s) due.")
    # list
    rows = d["leads"]
    if status:
        rows = [x for x in rows if x["status"] == status.lower()]
    elif which.strip().lower() not in ("all", "everything"):
        rows = [x for x in rows if x["status"] in OPEN]
    if not rows:
        return "No leads yet. Say 'add a lead: name, company, what they want'." if not d["leads"] else \
            "No leads match that."
    return f"Leads ({len(rows)}):\n" + "\n".join(_line(x) for x in rows[-30:])


def _due(d: dict, now: _dt.datetime | None = None) -> list[dict]:
    now = now or _dt.datetime.now()
    end = now.replace(hour=23, minute=59)
    out = []
    for x in d["leads"]:
        if x["status"] in OPEN and x.get("follow_up"):
            when = _dt.datetime.fromisoformat(x["follow_up"])
            has_time = bool(when.hour or when.minute)
            if (when <= now) if has_time else (when <= end):
                out.append(x)
    return sorted(out, key=lambda x: x["follow_up"])


def _draft(lead: dict, extra: str = "") -> str:
    b = _brand()
    notes = "\n".join(f"- {n['t']}: {n['text']}" for n in lead.get("notes", [])[-8:]) or "(no notes)"
    prompt = (f"Lead: {lead['name']}{' from ' + lead['company'] if lead.get('company') else ''}\n"
              f"Stage: {lead['status']}\nNotes:\n{notes}\n"
              + (f"What the owner wants to say: {extra}\n" if extra else "")
              + (f"About the business:\n{_brand_text(b)}\n" if b else "")
              + "Write the follow-up message (WhatsApp length unless the notes suggest email).")
    import brain
    try:
        text = brain.complete(prompt, DRAFT_SYSTEM, max_tokens=600, timeout=60)
    except Exception as e:
        return f"I couldn't draft it right now ({type(e).__name__})."
    to = f" ({lead['contact']})" if lead.get("contact") else ""
    return (f"Draft follow-up for {lead['name']}{to}:\n\n{text}\n\n(Not sent. Say 'send it' to message them, or ask "
            "me to change it.)")


# ---------------------------------------------------------------- follow-up reminders
def start():
    """A once-a-day nudge about follow-ups that are due (and one at the time set, for follow-ups with a time)."""
    global _started
    with _lock:
        if _started:
            return
        _started = True
    threading.Thread(target=_loop, name="crm-reminders", daemon=True).start()


def _loop():
    time.sleep(90)   # let JARVIS finish starting
    while True:
        try:
            _remind()
        except Exception:
            log.exception("crm reminders")
        time.sleep(600)


def _remind(now: _dt.datetime | None = None) -> str:
    now = now or _dt.datetime.now()
    if now.hour < 9:
        return ""
    today = now.strftime("%Y-%m-%d")
    with _lock:
        d = _crm()
        due = [x for x in _due(d, now) if x.get("reminded") != today]
        if not due:
            return ""
        for x in due:
            x["reminded"] = today
        _save_crm(d)
    names = ", ".join(x["name"] for x in due[:6]) + (f" and {len(due) - 6} more" if len(due) > 6 else "")
    text = f"Follow-up{'s' if len(due) > 1 else ''} due: {names}. Say 'draft a follow-up to {due[0]['name']}' for help."
    NOTIFY(text)
    return text


def desk() -> dict:
    """Leads for the holo desk: due follow-ups and the pipeline count."""
    d = _crm()
    due = _due(d)
    return {"due": [{"n": x["name"][:24], "s": x["status"]} for x in due[:5]], "due_n": len(due),
            "open": sum(1 for x in d["leads"] if x["status"] in OPEN)}
