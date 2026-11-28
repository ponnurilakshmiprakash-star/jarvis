"""Expense tracker: "spent 200 on lunch", "paid 1500 for the hostel mess", "where did my money go this month?",
"how much on food this week?", "set a food budget of 4000", "remove the last expense", "check my email for
payments".

Kept on this laptop (data/expenses.json). Email scanning happens only when asked: JARVIS reads the subject and
first lines of recent bank / UPI transaction alerts and asks the AI to pick out the amounts (debits only); each
email is counted once.
"""
from __future__ import annotations

import datetime as _dt
import json
import re

from settings import DATA, env, log, read_json, write_json

FILE = DATA / "expenses.json"
CURRENCY = env("JARVIS_CURRENCY_WORD", "rupees")
SYMBOL = env("JARVIS_CURRENCY_SYMBOL", "₹")
EMAIL_QUERY = ('newer_than:35d (debited OR "has been debited" OR spent OR "paid to" OR "payment of" OR "sent to" '
               'OR UPI OR "transaction alert" OR txn OR "amount of") -subject:(offer OR sale OR cashback OR win)')
CATEGORIES = {
    "food": r"lunch|dinner|breakfast|snack|food|meal|restaurant|cafe|coffee|tea|swiggy|zomato|pizza|burger|biryani|"
            r"canteen|mess|juice|dominos|kfc|mcdonald",
    "groceries": r"grocer|vegetable|fruit|milk|bigbasket|blinkit|zepto|instamart|supermarket|dmart|kirana",
    "transport": r"uber|ola|rapido|auto|cab|taxi|bus|train|metro|petrol|fuel|diesel|parking|toll|irctc|flight|ticket",
    "shopping": r"amazon|flipkart|myntra|ajio|meesho|cloth|shirt|shoe|dress|shopping|gadget|electronics",
    "bills": r"bill|recharge|electricity|wifi|broadband|internet|rent|mobile|airtel|jio|vodafone|vi\b|gas|water",
    "education": r"fee|fees|book|course|exam|tuition|college|stationery|xerox|print|udemy|coursera",
    "health": r"medicine|pharmacy|doctor|hospital|clinic|medical|apollo|gym|1mg|pharmeasy",
    "entertainment": r"movie|cinema|netflix|spotify|prime|hotstar|game|concert|party|bookmyshow|pvr|inox",
}


def money(x: float) -> str:
    return f"{x:,.0f} {CURRENCY}" if abs(x - round(x)) < 0.005 else f"{x:,.2f} {CURRENCY}"


def guess_category(note: str) -> str:
    low = note.lower()
    return next((c for c, pat in CATEGORIES.items() if re.search(pat, low)), "other")


def _load() -> dict:
    return read_json(FILE, {"items": [], "next_id": 1, "budgets": {}})


def _period(period: str, today: _dt.date | None = None) -> tuple[_dt.date, _dt.date, str]:
    today = today or _dt.date.today()
    p = (period or "month").lower()
    if "today" in p:
        return today, today, "today"
    if "yesterday" in p:
        d = today - _dt.timedelta(days=1)
        return d, d, "yesterday"
    if "last week" in p:
        start = today - _dt.timedelta(days=today.weekday() + 7)
        return start, start + _dt.timedelta(days=6), "last week"
    if "week" in p:
        return today - _dt.timedelta(days=today.weekday()), today, "this week"
    if "last month" in p:
        end = today.replace(day=1) - _dt.timedelta(days=1)
        return end.replace(day=1), end, end.strftime("in %B")
    if "year" in p:
        return today.replace(month=1, day=1), today, "this year"
    if "all" in p:
        return _dt.date(2000, 1, 1), today, "in total"
    return today.replace(day=1), today, "this month"


def _parse_date(text: str) -> str:
    if not text:
        return _dt.date.today().isoformat()
    low = text.lower().strip()
    if low == "today":
        return _dt.date.today().isoformat()
    if low == "yesterday":
        return (_dt.date.today() - _dt.timedelta(days=1)).isoformat()
    try:
        from dateutil import parser
        return parser.parse(text, dayfirst=True, default=_dt.datetime.now()).date().isoformat()
    except Exception:
        return _dt.date.today().isoformat()


def _budget_note(data: dict, category: str) -> str:
    budgets = data.get("budgets", {})
    start, end, _ = _period("month")
    notes = []
    for key in (category, "total"):
        if key in budgets:
            spent = sum(i["amount"] for i in data["items"] if start.isoformat() <= i["date"] <= end.isoformat()
                        and (key == "total" or i["category"] == key))
            pct = spent / budgets[key] * 100 if budgets[key] else 0
            if pct >= 100:
                notes.append(f"That's over your {key} budget for the month ({money(spent)} of {money(budgets[key])}).")
            elif pct >= 80:
                notes.append(f"You've used {pct:.0f}% of your {key} budget this month.")
    return (" " + " ".join(notes)) if notes else ""


def add(amount: float, note: str = "", category: str = "", date: str = "", source: str = "voice",
        ref: str = "") -> str:
    if not amount or amount <= 0:
        return "How much was it? I need an amount."
    data = _load()
    cat = (category or guess_category(note)).lower().strip()
    item = {"id": data["next_id"], "date": _parse_date(date), "amount": round(float(amount), 2), "category": cat,
            "note": note.strip()[:120], "source": source}
    if ref:
        item["ref"] = ref
    data["items"].append(item)
    data["next_id"] += 1
    write_json(FILE, data)
    detail = f" ({item['note']})" if item["note"] else ""
    return f"Noted: {money(item['amount'])} on {cat}{detail}.{_budget_note(data, cat)}"


def summary(period: str = "month", category: str = "") -> str:
    data = _load()
    start, end, label = _period(period)
    items = [i for i in data["items"] if start.isoformat() <= i["date"] <= end.isoformat()
             and (not category or i["category"] == category.lower())]
    if not items:
        return f"No expenses recorded {label}{f' for {category}' if category else ''}."
    total = sum(i["amount"] for i in items)
    if category:
        top = sorted(items, key=lambda i: -i["amount"])[:3]
        biggest = "; ".join(f"{money(i['amount'])} {i['note'] or ''}".strip() for i in top)
        return f"{money(total)} on {category} {label}, across {len(items)} payments. Biggest: {biggest}."
    by_cat: dict[str, float] = {}
    for i in items:
        by_cat[i["category"]] = by_cat.get(i["category"], 0) + i["amount"]
    parts = [f"{c} {money(v)} ({v / total * 100:.0f}%)" for c, v in sorted(by_cat.items(), key=lambda kv: -kv[1])]
    days = (min(end, _dt.date.today()) - start).days + 1
    avg = f" That's about {money(round(total / days))} a day." if days > 1 else ""
    budget = data.get("budgets", {}).get("total")
    left = ""
    if budget and label == "this month":
        left = f" {money(max(0, budget - total))} left of your {money(budget)} monthly budget."
    return f"You spent {money(total)} {label}: {', '.join(parts[:6])}.{avg}{left}"


def list_items(period: str = "week", limit: int = 15) -> str:
    data = _load()
    start, end, label = _period(period)
    items = [i for i in data["items"] if start.isoformat() <= i["date"] <= end.isoformat()][-limit:]
    if not items:
        return f"No expenses recorded {label}."
    return "\n".join(f"#{i['id']} {i['date']} {SYMBOL}{i['amount']:,.2f} {i['category']}"
                     f"{' - ' + i['note'] if i['note'] else ''}" for i in items)


def remove(which: str = "last") -> str:
    data = _load()
    if not data["items"]:
        return "There are no expenses to remove."
    if str(which).lower() in ("", "last", "latest", "previous"):
        item = data["items"][-1]
    else:
        num = re.sub(r"\D", "", str(which))
        item = next((i for i in data["items"] if num and i["id"] == int(num)), None)
        if item is None:
            words = str(which).lower().split()
            item = next((i for i in reversed(data["items"])
                         if words and all(w in f"{i['note']} {i['category']}".lower() for w in words)), None)
    if item is None:
        return f"I couldn't find an expense matching '{which}'."
    data["items"].remove(item)
    write_json(FILE, data)
    return f"Removed {money(item['amount'])} on {item['category']} ({item['date']})."


def set_budget(amount: float, category: str = "total") -> str:
    data = _load()
    cat = (category or "total").lower()
    if not amount or amount <= 0:
        data.get("budgets", {}).pop(cat, None)
        write_json(FILE, data)
        return f"Removed the {cat} budget."
    data.setdefault("budgets", {})[cat] = float(amount)
    write_json(FILE, data)
    return f"Monthly {cat} budget set to {money(amount)}.{_budget_note(data, cat)}"


EXTRACT = """Below are recent bank, card and UPI emails (subject and first lines). List every money OUT transaction
(debits, payments, UPI transfers sent, card spends). Skip credits/refunds received, offers, OTPs, failed or
pending transactions, statements and reminders of amounts due.
Reply with JSON only: a list of {"ref": "the #id at the start of the line", "date": "YYYY-MM-DD", "amount": number,
"merchant": "who was paid, short"}. Reply [] if there are none.

"""


def scan_email() -> str:
    import brain
    import mail_calendar
    try:
        mails = mail_calendar.check_email(False, 40, EMAIL_QUERY if mail_calendar._gmail() else "")
    except Exception as e:
        return f"Couldn't read your email ({type(e).__name__}). Say 'connect my Google account' if it isn't set up."
    if not mails or mails.startswith("No "):
        return "No payment emails in the last month."
    try:
        raw = brain.complete(EXTRACT + mails, max_tokens=3000, timeout=90)
        found = json.loads(re.search(r"\[.*\]", raw, re.S).group(0))
    except Exception as e:
        log.info("expenses: extraction failed (%s)", type(e).__name__)
        return "I couldn't make sense of the payment emails this time."
    data = _load()
    refs = {i.get("ref") for i in data["items"] if i.get("ref")}
    added, total = 0, 0.0
    for f in found:
        try:
            ref = str(f.get("ref", "")).strip()
            amount = float(str(f.get("amount", 0)).replace(",", ""))
            if amount <= 0 or (ref and ref in refs):
                continue
            merchant = str(f.get("merchant", ""))[:80]
            date = _parse_date(str(f.get("date", "")))
            dupe = any(i["date"] == date and abs(i["amount"] - amount) < 0.01 and i.get("source") == "email"
                       for i in data["items"])
            if dupe:
                continue
            data["items"].append({"id": data["next_id"], "date": date, "amount": round(amount, 2),
                                  "category": guess_category(merchant), "note": merchant, "source": "email",
                                  "ref": ref})
            data["next_id"] += 1
            refs.add(ref)
            added += 1
            total += amount
        except (TypeError, ValueError):
            continue
    write_json(FILE, data)
    log.info("expenses: %d payments added from email", added)
    if not added:
        return "No new payments in your email since the last check."
    return f"Added {added} payments from your email, {money(total)} in all. Say 'where did my money go this month?' for the breakdown."
