"""The second batch of JARVIS's tools: voice style, briefing, file search by content, webcam scanner, rewriting
selected text, tidying Downloads, intruder alert, find my laptop, expenses, the cloud companion, answering messages
and calls for the owner, calls JARVIS talks on, deep think, data analysis and background jobs.

tools.py imports this at the end and adds TOOLS / FUNCTIONS to its own lists. The app sets the globals in tools
(SPEAKER, PROACTIVE, INTRUDER, TELEGRAM, ...) at start-up.
"""
from __future__ import annotations

import threading

import tools
from tools import B, I, N, S, _enum, _schema


# ---------- voice style ----------
SAMPLE = "Good evening. All systems are online and at your disposal."


def voice_style(action: str = "status", voice: str = "", speed: str = "", pitch: str = "",
                effect: bool | None = None, sounds: bool | None = None) -> str:
    import voice as v
    if action == "list":
        cur = v.style()["voice"]
        return "Voices: " + "; ".join(f"{k}: {d}{' (current)' if k == cur else ''}" for k, (_, d) in v.VOICES.items())
    if action == "preview":
        key = voice.lower().strip()
        if key not in v.VOICES:
            return f"Unknown voice '{voice}'. Choose from: {', '.join(v.VOICES)}."
        if tools.SPEAKER is None:
            return "The speaker isn't available."
        tools.SPEAKER.say(SAMPLE, voice=v.VOICES[key][0])
        return f"Playing a sample of {key} now (not switched). Don't repeat the sample; just ask if they'd like it."
    if action == "reset":
        if v.STYLE_FILE.exists():
            v.STYLE_FILE.unlink()
        v.VOICE, v.VOICE_RATE, v.VOICE_PITCH = "en-GB-RyanNeural", "+8%", "+0Hz"
        v.VOICE_EFFECT, v.SOUNDS = False, True
        v._load_style()
        return "Voice back to the defaults: Ryan, normal speed and pitch, no effect, sounds on."
    if action == "set":
        changes = {}
        if voice:
            key = voice.lower().strip()
            if key not in v.VOICES:
                return f"Unknown voice '{voice}'. Choose from: {', '.join(v.VOICES)}."
            changes["voice"] = v.VOICES[key][0]
        if speed:
            changes["rate"] = _signed(speed, "%")
        if pitch:
            changes["pitch"] = _signed(pitch, "Hz")
        if effect is not None:
            changes["effect"] = bool(effect)
        if sounds is not None:
            changes["sounds"] = bool(sounds)
        if not changes:
            return "Nothing to change: say which voice, speed, pitch, effect or sounds."
        st = v.set_style(**changes)
        if changes.get("sounds"):
            v.sound("done")
        return "Voice now: " + _describe(st) + ". Reply in a sentence so they hear it."
    return "Voice: " + _describe(v.style()) + "."


def _signed(value: str, unit: str) -> str:
    import re
    m = re.search(r"([+-]?\d+(?:\.\d+)?)", str(value))
    n = float(m.group(1)) if m else 0.0
    n = max(-50, min(50, n)) if unit == "%" else max(-20, min(20, n))
    return f"{'+' if n >= 0 else '-'}{abs(int(n))}{unit}"


def _describe(st: dict) -> str:
    return (f"{st['voice']}, speed {st['rate']}, pitch {st['pitch']}, voice effect {'on' if st['effect'] else 'off'}, "
            f"sounds {'on' if st['sounds'] else 'off'}")


# ---------- briefing ----------
def briefing(action: str = "brief", which: str = "all") -> str:
    import briefing as br
    if action == "brief":
        return br.compose() + " (Say this briefing to the user as it is, in your own voice.)"
    p = tools.PROACTIVE
    if p is None:
        return "The briefing service isn't running."
    if action in ("on", "off"):
        return p.set(which, action == "on")
    return p.status()


# ---------- files by content ----------
def search_files(query: str = "", kind: str = "", days: int = 0, limit: int = 8, action: str = "search") -> str:
    import file_index
    idx = file_index.INDEX
    if action == "status":
        return idx.status()
    if action == "reindex":
        if idx.indexing:
            return "Already indexing. " + idx.status()
        threading.Thread(target=idx.index_pass, name="file-index-now", daemon=True).start()
        return "Re-reading your files in the background; new ones become searchable over the next few minutes."
    if not query.strip():
        return "What should the file be about?"
    hits = idx.search(query, kind, days, limit)
    if not hits:
        note = " (the index is still being built, so try again in a while)" if idx.indexing or not idx.last_pass else ""
        return (f"No file mentions that{note}. You could try find_files with part of the file name.")
    return "\n".join(f"{h['path']} (modified {h['modified']}): …{h['snippet']}…" for h in hits)


# ---------- scanner ----------
def scan_document(action: str = "new", name: str = "", color: bool = False) -> str:
    import scanner
    return scanner.scan(action, name, color)


# ---------- rewrite ----------
def rewrite_text(instruction: str = "", mode: str = "replace") -> str:
    import rewrite
    return rewrite.rewrite(instruction, mode)


# ---------- Downloads ----------
def tidy_downloads(action: str = "preview") -> str:
    import tidy
    return {"preview": tidy.preview, "tidy": tidy.tidy, "undo": tidy.undo,
            "duplicates": lambda: tidy.find_duplicates(False), "remove_duplicates": lambda: tidy.find_duplicates(True),
            "installers": lambda: tidy.old_installers(False),
            "clear_installers": lambda: tidy.old_installers(True)}.get(action, tidy.preview)()


# ---------- security ----------
def intruder_alert(action: str = "status") -> str:
    ia = tools.INTRUDER
    if ia is None:
        return "The intruder alert isn't available."
    if action in ("on", "off"):
        if action == "on" and (tools.TELEGRAM is None or not tools.TELEGRAM.ready):
            return "The intruder alert sends photos to your phone, so Telegram needs to be set up first."
        return ia.set(action == "on")
    return f"Intruder alert is {'on' if ia.on else 'off'}."


def find_my_laptop(action: str = "all") -> str:
    import security
    out = []
    tg = tools.TELEGRAM
    if action in ("locate", "all"):
        # The position goes straight to the owner's phone; the AI model never sees the coordinates.
        msg, note = security.locate()
        if not msg:
            out.append(note)
        elif tg is None or not tg.ready:
            out.append("Telegram isn't set up, so I can't send the laptop's location to your phone.")
        else:
            out.append(f"Sent the laptop's location to the owner's phone as a map link ({note}). The position "
                       "itself is only in that message: don't guess or repeat a place." if tg.send(msg)
                       else "Couldn't reach Telegram to send the location.")
    if action in ("photo", "all"):
        if tg is None or not tg.ready:
            out.append("Telegram isn't set up, so I can't send photos.")
        else:
            shot = security.photo()
            out.append(tg.send_photo(shot, "Webcam, just now") if shot else "The webcam isn't available.")
            out.append(tools.send_to_phone(text="", screenshot=True))
    if action == "lock":
        out.append(security.lock())
    if action == "alarm":
        say = tools.SPEAKER.say if tools.SPEAKER is not None else None
        out.append(security.alarm(say))
    return " ".join(x for x in out if x)


# ---------- expenses ----------
def expenses(action: str = "summary", amount: float = 0, note: str = "", category: str = "", date: str = "",
             period: str = "", which: str = "") -> str:
    import expenses as ex
    if action == "add":
        return ex.add(amount, note, category, date)
    if action == "list":
        return ex.list_items(period or "week")
    if action == "remove":
        return ex.remove(which or "last")
    if action == "budget":
        return ex.set_budget(amount, category or "total")
    if action == "scan_email":
        return ex.scan_email()
    return ex.summary(period or "month", category)


# ---------- cloud ----------
def cloud_status() -> str:
    import cloud
    return cloud.CLOUD.status()


# ---------- answering for the owner ----------
def answer_for_me(action: str = "status", what: str = "both", who: str = "") -> str:
    import answering
    if action in ("on", "off"):
        text = answering.set_mode(what or "both", action == "on")
        if action == "on" and what in ("calls", "both", "all", "") and not answering.cable_ready():
            text += (" Calls need VB-Audio Virtual Cable to carry my voice into the call, and it isn't installed, so "
                     "I can only handle messages for now.")
        if action == "on" and answering.AGENT is None:
            text += " (The answering service isn't running in this session.)"
        return text
    if action == "skip":
        return answering.set_skip(who, True)
    if action == "unskip":
        return answering.set_skip(who, False)
    agent = answering.AGENT
    if action == "last_call":
        return agent.last_call_text() if agent else "I haven't handled a call yet."
    if action == "recent":
        return agent.recent_text() if agent else "I haven't replied to any messages yet."
    if action == "hang_up":
        if agent and agent.call is not None:
            agent.call.cancel(end=True)
            return "Ending the call I'm on."
        return "I'm not on a call."
    return answering.status_text()


def call_for_me(to: str, purpose: str, app: str = "phone") -> str:
    import answering
    if answering.AGENT is None:
        return "The calling service isn't running in this session."
    if not (purpose or "").strip():
        return f"What should I say or ask when I call {to}?"
    return answering.AGENT.place_call(to, purpose.strip(), "whatsapp" if app == "whatsapp" else "phone")


# ---------- thinking, analysis, background ----------
def deep_think(question: str, context: str = "") -> str:
    import brain
    return brain.deep_think(question, context)


def analyze_data(path: str, question: str = "", sheet: str = "") -> str:
    import analysis
    return analysis.analyze(path, question, sheet)


def background_task(action: str = "start", task: str = "", which: str = "") -> str:
    import background
    jobs = background.JOBS
    if jobs is None:
        return "Background jobs aren't running in this session."
    if action == "start":
        return jobs.start(task)
    if action == "list":
        return jobs.list_text()
    if action == "result":
        return jobs.result(which)
    if action == "cancel":
        return jobs.cancel(which)
    return jobs.list_text()


# ---------- markets, paper trading, the broker, calls, marketing, leads, websites ----------
def stock_market(action: str = "quote", symbol: str = "", exchange: str = "", price: float = 0, percent: float = 0,
                 quantity: float = 0, avg_price: float = 0, period: str = "", call: bool = False,
                 which: str = "") -> str:
    import market
    return market.stock_market(action, symbol, exchange, price, percent, quantity, avg_price, period, call, which)


def paper_trade(action: str = "portfolio", symbol: str = "", quantity: float = 0, amount: float = 0,
                exchange: str = "") -> str:
    import market
    return market.paper_trade(action, symbol, quantity, amount, exchange)


def broker(action: str = "status", symbol: str = "", side: str = "", quantity: float = 0, order_type: str = "MARKET",
           price: float = 0, trigger_price: float = 0, product: str = "delivery", exchange: str = "NSE",
           after_market: bool = False, order_id: str = "") -> str:
    import broker as b
    return b.broker(action, symbol, side, quantity, order_type, price, trigger_price, product, exchange,
                    after_market, order_id)


def call_me(action: str = "now", message: str = "", in_minutes: float = 0, which: str = "") -> str:
    import callme
    return callme.call_me(action, message, in_minutes, which)


def marketing(action: str = "write", kind: str = "post", topic: str = "", platform: str = "", audience: str = "",
              tone: str = "", language: str = "", count: int = 0, details: str = "", name: str = "", what: str = "",
              place: str = "", offer: str = "", contact: str = "") -> str:
    import marketing as m
    return m.marketing(action, kind, topic, platform, audience, tone, language, count, details, name, what, place,
                       offer, contact)


def leads(action: str = "list", which: str = "", name: str = "", company: str = "", contact: str = "",
          source: str = "", status: str = "", value: float = 0, note: str = "", follow_up: str = "") -> str:
    import marketing as m
    return m.leads(action, which, name, company, contact, source, status, value, note, follow_up)


def website(action: str = "list", description: str = "", name: str = "", change: str = "", image_path: str = "",
            where: str = "") -> str:
    import sitebuilder
    return sitebuilder.website(action, description, name, change, image_path, where)


# ---------- YouTube studio ----------
def youtube_studio(action: str = "status", topic: str = "", format: str = "", which: str = "",
                   reference: str = "", angle: str = "") -> str:
    import youtube_studio as ys
    return ys.youtube_studio(action, topic, format, which, reference, angle)


def youtube_coach(action: str = "list", skill: str = "", text: str = "", thumb: str = "", path: str = "",
                  transcript: str = "", duration: float = 0, count: int = 0, min_multiple: float = 0) -> str:
    import yt_agent
    return yt_agent.coach(action, skill, text, thumb, path, transcript, duration, count, min_multiple)


# ---------- JARVIS Setup and the task observer (adapted skill packs) ----------
def jarvis_setup(action: str = "recommend", focus: str = "") -> str:
    import setup_advisor
    return setup_advisor.jarvis_setup(action, focus)


def task_observer(action: str = "review", ids: str = "", text: str = "") -> str:
    import task_observer as observer
    return observer.task_observer(action, ids, text)


def jcode(action: str = "run", task: str = "", workdir: str = "", context: str = "") -> str:
    import jcode_agent
    return jcode_agent.jcode(action, task, workdir, context)


def run_python(code: str) -> str:
    import code_runner
    return code_runner.run_python(code)


# ---------- holo desk ----------
def holo_desk(action: str = "open") -> str:
    desk = tools.DESK
    if desk is None:
        return "The holo desk isn't available."
    if action == "close":
        return desk.close()
    if action == "status":
        return desk.status()
    return desk.open()


CATEGORY = _enum("food", "groceries", "transport", "shopping", "bills", "education", "health", "entertainment",
                 "other", "total")

TOOLS = [
    {"name": "voice_style", "description": "Change how you sound, only when the user asks: 'list' the voices, 'preview' one (voice) without switching, 'set' any of voice (ryan, thomas, connor, christopher, andrew, william), speed ('+10%', '-5%'), pitch ('-3Hz' deeper, '+2Hz' higher), effect (true/false: the subtle film-style AI voice effect), sounds (true/false: HUD chimes); 'reset' to defaults; 'status'. Change only what they asked for.",
     "input_schema": _schema({"action": _enum("status", "list", "preview", "set", "reset"), "voice": S, "speed": S,
                              "pitch": S, "effect": B, "sounds": B}, ["action"])},
    {"name": "briefing", "description": "'brief' = a briefing right now (time, weather, first calendar event, deadlines due today/tomorrow, low battery): for 'brief me', 'morning briefing', 'what's on today?'. 'on'/'off' the automatic morning briefing (which='briefing') or the two-hour break nudge (which='nudge'), only when asked; 'status'.",
     "input_schema": _schema({"action": _enum("brief", "on", "off", "status"), "which": _enum("briefing", "nudge", "all")},
                             ["action"])},
    {"name": "search_files", "description": "Find files by what's INSIDE them or their topic (PDFs, Word, slides, spreadsheets, text/code, photos and scans of pages) in Desktop, Documents, Downloads and Pictures: 'the PDF about normalisation', 'my bonafide certificate', 'notes that mention photosynthesis'. query = distinctive words likely to be in the file; kind = pdf|word|slides|sheet|image|text; days = changed in the last N days. Returns paths with a snippet: then open_path or send_to_phone. action 'status' or 'reindex'.",
     "input_schema": _schema({"query": S, "kind": S, "days": I, "limit": I,
                              "action": _enum("search", "status", "reindex")}, [])},
    {"name": "scan_document", "description": "Scan a paper page with the webcam into a clean, straightened PDF in Documents\\JARVIS Scans: action 'new' (default, a new PDF) or 'add' (append a page to the latest scan: 'add another page', 'next page'); name = optional title ('physics record'); color = true for coloured pages or photos. Runs at once, so the page should already be in front of the camera.",
     "input_schema": _schema({"action": _enum("new", "add"), "name": S, "color": B}, [])},
    {"name": "rewrite_text", "description": "Rewrite the text the user has SELECTED in the app in front of them: instruction = what to do ('fix the grammar', 'make it formal', 'shorter', 'more polite', 'translate to Tamil', 'bullet points'...). mode 'replace' (default) pastes the result over the selection; mode 'reply' drafts a reply to the selected message and puts it on the clipboard (read it out briefly).",
     "input_schema": _schema({"instruction": S, "mode": _enum("replace", "reply")}, ["instruction"])},
    {"name": "tidy_downloads", "description": "Tidy the Downloads folder, only when asked: 'preview' what would move; 'tidy' loose files into folders by type; 'undo' the last tidy; 'duplicates' finds identical files and 'remove_duplicates' sends extra copies to the Recycle Bin (keeps one); 'installers' finds .exe/.msi older than 30 days and 'clear_installers' recycles them. Only remove after the user asks to remove.",
     "input_schema": _schema({"action": _enum("preview", "tidy", "undo", "duplicates", "remove_duplicates",
                                              "installers", "clear_installers")}, ["action"])},
    {"name": "intruder_alert", "description": "Intruder alert: when on, if someone uses the laptop while it's locked and doesn't unlock it, a webcam photo goes to the owner's phone (Telegram). 'on'/'off' only when the user asks; 'status'.",
     "input_schema": _schema({"action": _enum("on", "off", "status")}, ["action"])},
    {"name": "find_my_laptop", "description": "For the owner looking for this laptop (usually from Telegram: 'where's my laptop?'): 'locate' = sends a map link (Windows location, else the internet address) straight to their phone; 'photo' = webcam photo + screenshot sent to their phone; 'all' = both; 'lock' = lock Windows; 'alarm' = full-volume siren for 30 s. Lock and alarm only when asked.",
     "input_schema": _schema({"action": _enum("all", "locate", "photo", "lock", "alarm")}, ["action"])},
    {"name": "cloud_status", "description": "Whether JARVIS Cloud is set up and connected: the free script in the owner's Google account that answers their Telegram chat (files from Google Drive, calendar, deadlines, quick questions) while the laptop is off.",
     "input_schema": _schema({}, [])},
    {"name": "expenses", "description": "Expense tracker (money in the user's currency): 'add' amount + note (+ category, date) for 'spent 200 on lunch'; 'summary' for 'where did my money go?' (period: today|yesterday|week|last week|month|last month|year|all; optional category); 'list' entries; 'remove' (which: 'last', '#id' or words); 'budget' (amount; category or 'total'; 0 removes it); 'scan_email' reads recent bank/UPI payment emails, only when asked.",
     "input_schema": _schema({"action": _enum("add", "summary", "list", "remove", "budget", "scan_email"), "amount": N,
                              "note": S, "category": CATEGORY, "date": S, "period": S, "which": S}, ["action"])},
    {"name": "answer_for_me", "description": "Answering mode, only when the owner says so: JARVIS replies to their direct messages (WhatsApp, phone texts; never groups or automated senders) as a normal reply in the sender's language, and answers incoming calls as their assistant in the caller's language (usually Telugu or English), then reports to them. 'on'/'off' with what = messages|calls|both ('handle my messages', 'answer my calls while I'm in class', 'stop answering for me'); 'status'; 'skip'/'unskip' who = a contact JARVIS should leave alone; 'last_call' = the last call's summary and transcript; 'recent' = replies sent; 'hang_up' = end the call JARVIS is on.",
     "input_schema": _schema({"action": _enum("on", "off", "status", "skip", "unskip", "last_call", "recent",
                                              "hang_up"), "what": _enum("messages", "calls", "both"), "who": S},
                             ["action"])},
    {"name": "call_for_me", "description": "Call someone (contact name or number) and have JARVIS ITSELF talk to them about a task, in their language (Telugu or English), introducing itself as the owner's assistant, then report what they said: 'call Ravi and tell him I'll be late', 'ring the shop and ask if they're open on Sunday'. purpose = what to say/ask, in full. app = phone (default) or whatsapp. For the owner talking themselves, use make_call instead.",
     "input_schema": _schema({"to": S, "purpose": S, "app": _enum("phone", "whatsapp")}, ["to", "purpose"])},
    {"name": "deep_think", "description": "For hard problems that need careful reasoning (maths, logic puzzles, tricky comparisons, plans, decisions, debugging an idea, or 'think carefully/deeply about...'): several strong AI models work on it in parallel and the answers are cross-checked. Slower (up to a minute). question = the full problem; context = relevant details from the conversation.",
     "input_schema": _schema({"question": S, "context": S}, ["question"])},
    {"name": "analyze_data", "description": "Analyse a table of data (CSV, TSV, Excel, JSON) with real calculations: totals, averages, trends, comparisons, top/bottom items, and charts ('analyse my expenses sheet', 'which month did I spend most in marks.xlsx', 'chart attendance by subject'). path = full path or file name words (searched in Desktop, Documents, Downloads); question = what to find out; sheet = Excel sheet name if not the first. Charts open on screen and are saved in Documents\\JARVIS Analysis.",
     "input_schema": _schema({"path": S, "question": S, "sheet": S}, ["path"])},
    {"name": "background_task", "description": "Work on something in the background while the conversation carries on ('research the best laptops under 60k in the background', 'look into scholarships for B.Tech students and tell me later'): 'start' with task (in full); 'list' jobs; 'result' (which = '#2', 'last' or words) reads a finished report; 'cancel'. Reports are saved in the JARVIS Notes folder and the owner is told when one finishes.",
     "input_schema": _schema({"action": _enum("start", "list", "result", "cancel"), "task": S, "which": S},
                             ["action"])},
    {"name": "holo_desk", "description": "The holo desk: JARVIS's full-screen holographic command centre / dashboard window (live orb, conversation, system telemetry, today's calendar, deadlines, routines, active operations, screen time, spending). 'open' (show me the desk, dashboard, command center, HUD, mission control), 'close', 'status'.",
     "input_schema": _schema({"action": _enum("open", "close", "status")}, ["action"])},
    {"name": "stock_market", "description": "Share market facts from live prices (Yahoo Finance; Indian NSE/BSE listings first, also US shares, indices, gold, crude, crypto, currencies). 'quote' (symbol = one or several names or tickers, comma-separated: 'what's Reliance at?', 'TCS, Infosys and Wipro'); 'summary' ('how are the markets?': Nifty, Sensex, Bank Nifty and the watchlist); 'history' (period: week, month, 6 months, year, this year, 5 years...); 'news'; 'chart' (opens it in the browser); watchlist: 'watch_add', 'watch_remove', 'watchlist'; price alerts: 'alert_add' ('tell me when HDFC Bank goes above 1800': price = target, or percent = move from now such as -3; call = true to also ring their phone), 'alerts', 'alert_remove' (which = '#2', a name or 'all'); a record of shares they own elsewhere: 'holding_add' (quantity, avg_price), 'holding_remove', 'portfolio' (value and P&L). exchange = NSE, BSE or US to force a listing. Report facts and numbers only: never recommend buying or selling or predict prices; if asked what to buy, give the relevant facts and say you aren't a financial adviser.",
     "input_schema": _schema({"action": _enum("quote", "summary", "history", "news", "chart", "watch_add",
                                              "watch_remove", "watchlist", "alert_add", "alerts", "alert_remove",
                                              "holding_add", "holding_remove", "portfolio"),
                              "symbol": S, "exchange": S, "price": N, "percent": N, "quantity": N, "avg_price": N,
                              "period": S, "call": B, "which": S}, ["action"])},
    {"name": "paper_trade", "description": "Paper trading: practise buying and selling shares with pretend money (starts with 1,00,000) at real live prices, no risk. 'buy' / 'sell' (symbol; quantity, or amount of money to spend; sell with no quantity sells all), 'portfolio' (positions, P&L, cash), 'history', 'reset'. Use it whenever they say paper, practice, virtual, demo or pretend trading, never for real orders.",
     "input_schema": _schema({"action": _enum("buy", "sell", "portfolio", "history", "reset"), "symbol": S,
                              "quantity": N, "amount": N, "exchange": S}, ["action"])},
    {"name": "broker", "description": "The owner's REAL Upstox share-trading account (real money). 'connect' (opens Upstox's sign-in page in the browser; needed about once a day), 'disconnect', 'status', 'funds', 'holdings', 'positions', 'orders' (today's orders and whether they filled). 'place_order' only when the owner explicitly asks to buy or sell for real: side buy|sell, symbol, quantity, order_type market|limit|SL|SL-M, price (limit price), trigger_price (stop-loss), product delivery|intraday, after_market true to queue it while the market is closed. 'cancel_order' (order_id or 'last'). Every order and cancel is read back and needs the owner's yes; orders above their set limit are refused. If it isn't clear whether they mean real money or paper trading, ask. Never suggest what to buy or sell.",
     "input_schema": _schema({"action": _enum("connect", "disconnect", "status", "funds", "holdings", "positions",
                                              "orders", "place_order", "cancel_order"),
                              "symbol": S, "side": _enum("buy", "sell"), "quantity": N,
                              "order_type": _enum("market", "limit", "SL", "SL-M"), "price": N, "trigger_price": N,
                              "product": _enum("delivery", "intraday"), "exchange": _enum("NSE", "BSE"),
                              "after_market": B, "order_id": S}, ["action"])},
    {"name": "call_me", "description": "Ring the OWNER's own phone (a Twilio phone call when set up, else a CallMeBot Telegram voice call; a voice reads out a short message; if the call can't get through, an urgent ntfy alert on the phone), only when they ask: 'call me in 20 minutes to remind me to leave', 'call me now'. 'now' (message), 'later' (message + in_minutes), 'list', 'cancel' (which = '#2', words or 'all'), 'status'. Keep the message short and free of private details (it passes through the calling service). For a clock time or a daily call, schedule a routine whose prompt says to call them. To call other people use make_call or call_for_me.",
     "input_schema": _schema({"action": _enum("now", "later", "list", "cancel", "status"), "message": S,
                              "in_minutes": N, "which": S}, ["action"])},
    {"name": "marketing", "description": "Sales and marketing help. 'write' ready-to-use content: kind = post|caption|ad|product (description)|email (campaign)|whatsapp (broadcast)|blog|script (short video / Reels / Shorts)|slogan|hashtags|plan (content calendar)|pitch; topic = the product, offer or subject; optional platform, audience, tone, language, count, details. Saved in Documents\\JARVIS Marketing. 'brand' saves or shows the business profile used for all writing (name, what it sells, audience, tone, place, offer, contact, language). 'research' starts a background market-research report on topic (+ place): customers, competitors, prices, demand, opportunities, next steps. 'folder' opens the saved content.",
     "input_schema": _schema({"action": _enum("write", "brand", "brand_clear", "research", "folder"),
                              "kind": _enum("post", "caption", "ad", "product", "email", "whatsapp", "blog", "script",
                                            "slogan", "hashtags", "plan", "pitch"),
                              "topic": S, "platform": S, "audience": S, "tone": S, "language": S, "count": I,
                              "details": S, "name": S, "what": S, "place": S, "offer": S, "contact": S},
                             ["action"])},
    {"name": "leads", "description": "Leads and customers tracker (a small CRM) with follow-up reminders: 'add' (name, company, contact, source, value, note, follow_up such as 'friday' or 'tomorrow 5pm'); 'update' (which = name or #id; status new|contacted|interested|proposal|won|lost, value, note, follow_up, or follow_up 'none'); 'show'; 'list' (status filter; which 'all' includes won and lost); 'due' (who to follow up with); 'summary' (pipeline); 'remove'; 'draft_followup' (an AI-written follow-up message for that lead; note = what to say). Nothing is ever sent to a lead from here.",
     "input_schema": _schema({"action": _enum("add", "update", "show", "list", "due", "summary", "remove",
                                              "draft_followup"),
                              "which": S, "name": S, "company": S, "contact": S, "source": S,
                              "status": _enum("new", "contacted", "interested", "proposal", "won", "lost"),
                              "value": N, "note": S, "follow_up": S}, ["action"])},
    {"name": "website", "description": "Build websites. 'create' (description = who or what it's for, sections, colours, contact or WhatsApp number; name optional) writes a one-page site and opens it in the browser; 'edit' (change = what to change; name = which site, default the latest); 'undo' (the last change); 'add_image' (image_path, where on the page); 'preview'; 'list'; 'folder'. 'publish' puts it on the internet (GitHub Pages) ONLY when the owner explicitly says publish / put it online / make it live, and they confirm; 'unpublish' takes it down. Sites are kept in Documents\\JARVIS Sites.",
     "input_schema": _schema({"action": _enum("create", "edit", "undo", "add_image", "preview", "list", "folder",
                                              "publish", "unpublish"),
                              "description": S, "name": S, "change": S, "image_path": S, "where": S}, ["action"])},
    {"name": "youtube_studio", "description": "YouTube studio for the owner's faceless YouTube channel (tech and AI explainers): makes ORIGINAL videos (own script and analysis, AI voice, stock footage, burned-in captions, thumbnail) saved in Documents\\JARVIS Studio for the owner to review. 'research' = most-viewed recent videos and original video ideas (topic optional; default the channel niche); 'script' = research the topic and write an original script (format short = vertical Short, the default, or long = 6-8 min; angle = the take they want; reference = a transcript or link they hand over, used only as research notes, never copied); 'make' = the whole video in the background from topic, or from an existing script (which); 'status' = progress and projects; 'open' (which) plays the video; 'upload_private' (which) uploads it to YouTube as PRIVATE, ONLY when the owner explicitly asks to upload. 'autopilot' = status of the daily automatic Shorts (the owner's standing choice: JARVIS picks a fresh topic, makes, checks and uploads up to 3 a day by itself); 'autopilot_off' / 'autopilot_on' = the owner stops or restarts that (on only when the owner asks). 'stats' = the channel's subscribers, views and most-watched videos, with the change since the last daily report (also sent by itself every evening). Never retell or re-upload other creators' videos.",
     "input_schema": _schema({"action": _enum("research", "script", "make", "status", "open", "upload_private",
                                               "autopilot", "autopilot_on", "autopilot_off", "stats"),
                              "topic": S, "format": _enum("short", "long"), "which": S, "reference": S,
                              "angle": S}, ["action"])},
    {"name": "youtube_coach", "description": "YouTube coach (the YouTube agent skill pack): modes that WRITE and CHECK for the owner's channel, never publish. 'guide' (skill) loads a mode's instructions; then follow them: yt-script (a script from an idea: hooks off 21 formulas, scored, then the beat-by-beat script), yt-package (title + thumbnail as one pairing), yt-edit (edit decision list from a transcript), yt-comment (triage comments, replies in the owner's voice, which to pin), yt-plan (a week of uploads that fits their hours), yt-viral (what's working in the niche, by multiple over each channel's own median), yt-retention (where viewers leave, from a YouTube Studio retention CSV), yt-shorts (Shorts hidden in a long video), yt-seo (description, tags, the queries it should win), yt-chapters (chapters that render), yt-audit (the channel, ending in ONE fix). Tools: 'hook' scores hooks (text, one per line); 'title' lints titles with the thumbnail words (text, one per line; thumb); 'edit' / 'chapters' (path = transcript .srt/.vtt/Whisper .json; count = chapters wanted); 'retention' (path = the CSV; transcript; duration in seconds); 'viral' (path = JSON list of {channel, title, views, url}, 4+ per channel; min_multiple); 'formulas' = the 21 hook formulas; 'voice' shows the owner's voice profile, or saves it (text) only when the owner gives or approves it; 'list'. Making and uploading the channel's own videos is youtube_studio.",
     "input_schema": _schema({"action": _enum("list", "guide", "hook", "title", "edit", "chapters", "retention",
                                               "viral", "formulas", "voice"),
                              "skill": _enum("yt-script", "yt-package", "yt-edit", "yt-comment", "yt-plan", "yt-viral",
                                             "yt-retention", "yt-shorts", "yt-seo", "yt-chapters", "yt-audit"),
                              "text": S, "thumb": S, "path": S, "transcript": S, "duration": N, "count": I,
                              "min_multiple": N}, ["action"])},
    {"name": "jarvis_setup", "description": "JARVIS Setup (adapted from Anthropic's Claude Code Setup plugin): recommends automations from how the owner actually uses JARVIS: routines, watchers, learnt skills, skill packs, connections, background jobs, settings. Use when they ask what to automate or set up, how to get more out of JARVIS, or for recommendations. 'recommend' returns the instructions plus a usage profile built on this laptop (focus = one category, e.g. 'routines', for 3-5 ideas); follow them. Read-only: set nothing up until the owner picks one. 'profile' = just the usage profile; 'about'.",
     "input_schema": _schema({"action": _enum("recommend", "profile", "about"), "focus": S}, [])},
    {"name": "task_observer", "description": "Task observer (adapted from the Task Observer skill): JARVIS logs where it fell short (the owner's corrections, repeated requests, tool errors, failed, stuck or slow requests). 'review' (when the owner asks to review your observations, what you've noticed, or how you could do better) returns the instructions plus the grouped observations: propose small evidenced improvements and change nothing until the owner approves; 'report' (text = the approved proposals) saves code changes for Claude Code; 'resolve' (ids) marks observations dealt with; 'list'; 'forget' deletes them all (only when asked).",
     "input_schema": _schema({"action": _enum("review", "list", "resolve", "report", "forget"), "ids": S,
                              "text": S}, [])},
    {"name": "jcode", "description": "Run Jcode, JARVIS's autonomous coding agent, on a software task. 'run' uses Claude Sonnet 5.5 as the primary coding brain; 'review' uses Claude Opus 5.5 as the advisor to review bugs, regressions and missing requirements; 'status' reports whether Jcode is ready. workdir is optional and defaults to the JARVIS repository.",
     "input_schema": _schema({"action": _enum("run", "review", "status"), "task": S, "workdir": S,
                              "context": S}, ["action"])},
    {"name": "run_python", "description": "Run Python code on this laptop for exact answers and return what it prints (a bare last line's value is printed too): calculate, compute, maths, percentages, interest and EMI, unit and currency conversions with a given rate, dates and ages, statistics, probability and simulations, sorting and counting, text processing, reading a file the owner names. Standard library plus numpy, pandas and scipy; no internet, no installing, no writing or deleting files, no controlling the computer; 20 s limit.",
     "input_schema": _schema({"code": S}, ["code"])},
]

FUNCTIONS = {
    "voice_style": voice_style, "briefing": briefing, "search_files": search_files, "scan_document": scan_document,
    "rewrite_text": rewrite_text, "tidy_downloads": tidy_downloads, "intruder_alert": intruder_alert,
    "find_my_laptop": find_my_laptop, "expenses": expenses, "cloud_status": cloud_status,
    "answer_for_me": answer_for_me, "call_for_me": call_for_me, "deep_think": deep_think, "analyze_data": analyze_data,
    "background_task": background_task, "holo_desk": holo_desk, "stock_market": stock_market,
    "paper_trade": paper_trade, "broker": broker, "call_me": call_me, "marketing": marketing, "leads": leads,
    "website": website, "youtube_studio": youtube_studio, "youtube_coach": youtube_coach,
    "jarvis_setup": jarvis_setup, "task_observer": task_observer, "jcode": jcode, "run_python": run_python,
}
