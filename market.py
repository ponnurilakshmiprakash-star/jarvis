"""Markets: live share prices and indices, a watchlist, price alerts, your own portfolio and paper trading.

"What's Reliance at?", "how are the markets?", "how has TCS done this year?", "add Infosys to my watchlist",
"tell me when HDFC Bank goes above 1800" (add "and call me" to be phoned), "I own 10 TCS at 3400",
"paper trade: buy 5 Reliance", "how's my paper portfolio?".

Prices come from Yahoo Finance's public chart data (no account or key; some exchanges are delayed a few minutes).
What you keep (watchlist, alerts, holdings, the paper account) stays on this laptop in data/market.json; only the
symbols you look up are sent to Yahoo. Nothing here touches real money: real orders are broker.py's job, and it
always asks first. JARVIS reports numbers and news; it doesn't tell you what to buy or sell.
"""
from __future__ import annotations

import concurrent.futures
import datetime as _dt
import json
import re
import threading
import time
import urllib.parse
import urllib.request
from typing import Callable

from settings import DATA, env, log, read_json, write_json

FILE = DATA / "market.json"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
CHART = "https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range={rng}&interval={step}"
SEARCH = "https://query1.finance.yahoo.com/v1/finance/search?q={q}&quotesCount=8&newsCount=0"
PAGE = "https://finance.yahoo.com/quote/{sym}"
HOME = env("JARVIS_MARKET_CURRENCY", "INR").upper()      # the paper account's currency
PAPER_CASH = float(env("JARVIS_PAPER_CASH", "100000") or 100000)
QUOTE_TTL = 20          # seconds a price is reused
OPEN_EVERY = 60         # alert checks while that market is open...
CLOSED_EVERY = 900      # ...and while it's shut
MAX_WATCH = 25
SIGN = {"INR": "₹", "USD": "$", "EUR": "€", "GBP": "£", "JPY": "¥", "CNY": "¥", "AUD": "A$", "CAD": "C$",
        "SGD": "S$", "HKD": "HK$", "CHF": "CHF "}
INDICES = [("NIFTY 50", "^NSEI"), ("SENSEX", "^BSESN"), ("BANK NIFTY", "^NSEBANK")]
ALIASES = {
    "nifty": "^NSEI", "nifty 50": "^NSEI", "nifty50": "^NSEI", "sensex": "^BSESN", "bse sensex": "^BSESN",
    "bank nifty": "^NSEBANK", "banknifty": "^NSEBANK", "nifty bank": "^NSEBANK", "nifty it": "^CNXIT",
    "nifty next 50": "^NSMIDCP", "nifty midcap": "^NSEMDCP50", "india vix": "^INDIAVIX", "vix": "^INDIAVIX",
    "nifty fmcg": "^CNXFMCG", "nifty pharma": "^CNXPHARMA", "nifty auto": "^CNXAUTO", "nifty metal": "^CNXMETAL",
    "dow": "^DJI", "dow jones": "^DJI", "nasdaq": "^IXIC", "s&p 500": "^GSPC", "s&p": "^GSPC", "sp500": "^GSPC",
    "ftse": "^FTSE", "nikkei": "^N225", "hang seng": "^HSI", "dax": "^GDAXI",
    "gold": "GC=F", "silver": "SI=F", "crude": "CL=F", "crude oil": "CL=F", "brent": "BZ=F", "natural gas": "NG=F",
    "bitcoin": "BTC-USD", "btc": "BTC-USD", "ethereum": "ETH-USD", "eth": "ETH-USD",
    "dollar": "USDINR=X", "usd inr": "USDINR=X", "usd to inr": "USDINR=X", "rupee": "USDINR=X",
    "euro": "EURINR=X", "pound": "GBPINR=X",
}
NOT_TRADABLE = {"INDEX", "CURRENCY", "FUTURE", "OPTION"}

ALERT: Callable[[str], None] = lambda text: log.info("market alert: %s", text)   # set by the app
_lock = threading.RLock()
_cache: dict[str, tuple[float, dict]] = {}
_names: dict[str, tuple[str, str]] = {}   # what was asked -> (symbol, name)
_wake = threading.Event()
_started = False


class MarketError(RuntimeError):
    pass


# ---------------------------------------------------------------- data from Yahoo
def _get(url: str, timeout: float = 10) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read(3_000_000))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise MarketError("not found") from None
        raise MarketError(f"the price service answered {e.code}") from None
    except (OSError, ValueError) as e:
        raise MarketError(f"couldn't reach the price service ({type(e).__name__})") from None


def quote(sym: str, fresh: bool = False) -> dict:
    """The latest price of a Yahoo symbol, with the day's move."""
    sym = sym.strip().upper()
    hit = _cache.get(sym)
    if hit and not fresh and time.time() - hit[0] < QUOTE_TTL:
        return hit[1]
    data = _get(CHART.format(sym=urllib.parse.quote(sym, safe=".-="), rng="1d", step="5m"))
    try:
        meta = data["chart"]["result"][0]["meta"]
    except (KeyError, IndexError, TypeError):
        err = ((data.get("chart") or {}).get("error") or {}).get("description") if isinstance(data, dict) else ""
        raise MarketError(err or f"no price for {sym}") from None
    price, prev = meta.get("regularMarketPrice"), meta.get("chartPreviousClose") or meta.get("previousClose")
    if price is None:
        raise MarketError(f"no price for {sym}")
    cur, scale = meta.get("currency") or "", 1.0
    if cur == "GBp":    # London prices in pence
        cur, scale = "GBP", 0.01
    period = (meta.get("currentTradingPeriod") or {}).get("regular") or {}
    now = time.time()
    q = {"sym": sym, "name": meta.get("longName") or meta.get("shortName") or sym,
         "price": price * scale, "prev": (prev or price) * scale, "cur": cur,
         "exchange": meta.get("fullExchangeName") or meta.get("exchangeName") or "",
         "type": (meta.get("instrumentType") or "").upper(),
         "high": (meta.get("regularMarketDayHigh") or 0) * scale, "low": (meta.get("regularMarketDayLow") or 0) * scale,
         "h52": (meta.get("fiftyTwoWeekHigh") or 0) * scale, "l52": (meta.get("fiftyTwoWeekLow") or 0) * scale,
         "volume": meta.get("regularMarketVolume") or 0, "time": meta.get("regularMarketTime") or 0,
         "open": bool(period and period.get("start", 0) <= now < period.get("end", 0))}
    q["change"] = q["price"] - q["prev"]
    q["pct"] = q["change"] / q["prev"] * 100 if q["prev"] else 0.0
    _cache[sym] = (now, q)
    return q


def quotes(syms: list[str]) -> dict[str, dict | Exception]:
    """Several prices at once (fetched side by side)."""
    out: dict[str, dict | Exception] = {}
    if not syms:
        return out
    with concurrent.futures.ThreadPoolExecutor(min(6, len(syms))) as pool:
        futures = {pool.submit(quote, s): s for s in syms}
        for f in concurrent.futures.as_completed(futures):
            try:
                out[futures[f]] = f.result()
            except Exception as e:
                out[futures[f]] = e
    return out


def fx(cur: str) -> float:
    """How many units of the home currency one unit of `cur` buys."""
    cur = (cur or HOME).upper()
    return 1.0 if cur == HOME else quote(f"{cur}{HOME}=X")["price"]


def resolve(text: str, exchange: str = "") -> tuple[str, str]:
    """'reliance', 'TCS', 'nifty', 'apple' -> (Yahoo symbol, name). Indian listings first (NSE, then BSE) unless
    exchange says otherwise (NSE, BSE, US or any)."""
    raw = (text or "").strip().strip(".?!")
    if not raw:
        raise MarketError("Which share or index?")
    key = re.sub(r"\s+", " ", raw.lower())
    key = re.sub(r"\b(?:share price|shares?|stocks?|price|index|ltd\.?|limited|the|of)\b", " ", key)
    key = re.sub(r"\s+", " ", key).strip()
    ex = (exchange or "").strip().upper()
    if key in ALIASES:
        sym = ALIASES[key]
        return sym, _names.get(sym, (sym, raw.upper()))[1]
    cache_key = f"{key}|{ex}"
    if cache_key in _names:
        return _names[cache_key]
    if re.fullmatch(r"\^[A-Z0-9.]+|[A-Z0-9&-]+\.(?:NS|BO|[A-Z]{1,2})|[A-Z]{6}=X|[A-Z]{1,3}=F|[A-Z0-9]{2,6}-[A-Z]{3}",
                    raw.upper()) and not raw.islower():
        q = quote(raw.upper())
        _names[cache_key] = (q["sym"], q["name"])
        return _names[cache_key]
    if HOME == "INR" and ex in ("", "NSE", "INDIA", "BSE") and re.fullmatch(r"[A-Z0-9&-]{2,15}", raw):
        try:   # a ticker typed in capitals (TCS, SBIN, M&M): the Indian listing first
            q = quote(raw + (".BO" if ex == "BSE" else ".NS"))
            _names[cache_key] = (q["sym"], q["name"])
            return _names[cache_key]
        except MarketError:
            pass
    try:
        found = _get(SEARCH.format(q=urllib.parse.quote(key or raw))).get("quotes") or []
    except MarketError:
        found = []
    found = [f for f in found if f.get("symbol") and (f.get("quoteType") or "").upper() in
             ("EQUITY", "ETF", "INDEX", "MUTUALFUND", "CRYPTOCURRENCY", "CURRENCY", "FUTURE")]
    if not found:
        bare = re.sub(r"[^A-Za-z0-9&-]", "", raw).upper()
        for suffix in ((".NS", ".BO") if ex in ("", "NSE", "BSE", "INDIA") else ("",)):
            if ex == "BSE" and suffix == ".NS":
                continue
            try:
                q = quote(bare + suffix)
                _names[cache_key] = (q["sym"], q["name"])
                return _names[cache_key]
            except MarketError:
                continue
        raise MarketError(f"I couldn't find a share or index called '{raw}'.")

    def pick(code: str):
        return next((f for f in found if (f.get("exchange") or "").upper() == code), None)

    choice = None
    if ex in ("NSE", "NSI"):
        choice = pick("NSI")
    elif ex == "BSE":
        choice = pick("BSE")
    elif ex in ("US", "USA", "NASDAQ", "NYSE"):
        choice = next((f for f in found if (f.get("exchange") or "").upper() in ("NMS", "NYQ", "NGM", "NCM", "ASE",
                                                                                  "PCX", "BTS")), None)
    elif ex in ("", "INDIA"):
        first = (found[0].get("exchange") or "").upper()
        if first not in ("NSI", "BSE"):
            words = set(re.findall(r"[a-z]{3,}", key))
            for f in found[:5]:   # an Indian listing of the same company beats a foreign one
                name = f"{f.get('shortname', '')} {f.get('longname', '')} {f['symbol']}".lower()
                if (f.get("exchange") or "").upper() in ("NSI", "BSE") and words and words <= set(re.findall(
                        r"[a-z]{3,}", name)):
                    choice = f
                    break
        if choice is None and first in ("NSI", "BSE"):
            choice = pick("NSI") or found[0]
    choice = choice or found[0]
    sym = choice["symbol"].upper()
    name = choice.get("longname") or choice.get("shortname") or sym
    _names[cache_key] = (sym, name)
    _names[sym] = (sym, name)
    return sym, name


# ---------------------------------------------------------------- words
def money(x: float, cur: str = "") -> str:
    cur = (cur or HOME).upper()
    sign = SIGN.get(cur, cur + " ")
    neg = "-" if x < 0 else ""
    x = abs(x)
    return f"{neg}{sign}{x:,.0f}" if x >= 100000 else f"{neg}{sign}{x:,.2f}"


def _pct(p: float) -> str:
    return f"{round(p, 2) + 0.0:+.2f}%"


def _amt(x: float, q: dict) -> str:
    """A price, or an index level (points, no currency sign)."""
    if q.get("type") == "INDEX" or q.get("sym", "").startswith("^"):
        return f"{x:,.2f}"
    return money(x, q.get("cur", ""))


def _short(name: str) -> str:
    name = re.sub(r"\s*\((?:the\s)?\)$", "", name)
    return re.sub(r"\s+(?:Limited|Ltd\.?|Inc\.?|Corporation|Corp\.?|Company|plc)$", "", name, flags=re.I).strip()


def describe(q: dict, full: bool = True) -> str:
    move = "flat" if abs(q["pct"]) < 0.005 else (
        f"{'up' if q['change'] > 0 else 'down'} {_amt(abs(q['change']), q)} ({_pct(q['pct'])})")
    where = f"{q['sym']}{', ' + q['exchange'] if q['exchange'] else ''}"
    text = f"{_short(q['name'])} ({where}): {_amt(q['price'], q)}, {move} today"
    if not full:
        return text + "."
    bits = []
    if q["high"] and q["low"]:
        bits.append(f"day range {_amt(q['low'], q)}–{_amt(q['high'], q)}")
    if q["h52"] and q["l52"]:
        bits.append(f"52-week range {_amt(q['l52'], q)}–{_amt(q['h52'], q)}")
    when = ""
    if q["time"]:
        when = _dt.datetime.fromtimestamp(q["time"]).strftime("%d %b %H:%M")
    bits.append(("market open" if q["open"] else "market closed") + (f", last trade {when}" if when else ""))
    rest = "; ".join(bits)
    return text + ". " + rest[:1].upper() + rest[1:] + "."


# ---------------------------------------------------------------- what's kept on the laptop
def _load() -> dict:
    d = read_json(FILE, {})
    d.setdefault("watch", [])
    d.setdefault("names", {})
    d.setdefault("alerts", [])
    d.setdefault("holdings", {})
    d.setdefault("next_alert", 1)
    return d


def _save(d: dict):
    FILE.parent.mkdir(parents=True, exist_ok=True)
    write_json(FILE, d)


def _many(text: str) -> list[str]:
    return [p.strip() for p in re.split(r",|;|\band\b|&(?=\s)|\n", text or "") if p.strip()]


# ---------------------------------------------------------------- the tool: prices, watchlist, alerts, holdings
def stock_market(action: str = "quote", symbol: str = "", exchange: str = "", price: float = 0,
                 percent: float = 0, quantity: float = 0, avg_price: float = 0, period: str = "",
                 call: bool = False, which: str = "") -> str:
    action = (action or "quote").lower().strip()
    try:
        if action == "quote":
            return _quote_words(symbol, exchange)
        if action == "summary":
            return summary()
        if action == "history":
            return history(symbol, period, exchange)
        if action == "news":
            sym, name = resolve(symbol, exchange)
            import tools
            return f"News about {_short(name)} ({sym}):\n" + tools.get_news(f"{_short(name)} share", 6)
        if action == "chart":
            sym, name = resolve(symbol, exchange)
            import webbrowser
            webbrowser.open(PAGE.format(sym=urllib.parse.quote(sym, safe="^=.-")))
            return f"Opened the chart for {_short(name)} ({sym})."
        if action in ("watch_add", "watch_remove", "watchlist"):
            return watchlist(action, symbol, exchange)
        if action in ("alert_add", "alerts", "alert_remove"):
            return alerts(action, symbol, exchange, price, percent, call, which)
        if action in ("holding_add", "holding_remove", "portfolio"):
            return holdings(action, symbol, exchange, quantity, avg_price)
        return f"Unknown market action '{action}'."
    except MarketError as e:
        return str(e) if str(e).endswith((".", "?")) else f"Market data: {e}."


def _quote_words(symbol: str, exchange: str) -> str:
    names = _many(symbol) or ["nifty", "sensex"]
    if len(names) == 1:
        sym, _ = resolve(names[0], exchange)
        return describe(quote(sym))
    lines = []
    for n in names[:12]:
        try:
            sym, _ = resolve(n, exchange)
            lines.append(describe(quote(sym), full=False))
        except MarketError as e:
            lines.append(f"{n}: {e}")
    return "\n".join(lines)


def summary() -> str:
    d = _load()
    syms = [s for _, s in INDICES] + [s for s in d["watch"] if s not in dict(INDICES).values()]
    got = quotes(syms)
    lines, movers, open_now = [], [], False
    for label, s in INDICES:
        q = got.get(s)
        if isinstance(q, dict):
            open_now = open_now or q["open"]
            lines.append(f"{label} {q['price']:,.2f} ({_pct(q['pct'])})")
    for s in d["watch"]:
        q = got.get(s)
        if isinstance(q, dict):
            movers.append(q)
    out = ("Indian markets are open. " if open_now else "Indian markets are closed (last close). ") + \
        ("; ".join(lines) + "." if lines else "I couldn't get the index prices.")
    if movers:
        movers.sort(key=lambda q: q["pct"], reverse=True)
        out += "\nYour watchlist: " + "; ".join(f"{_short(q['name'])} {_amt(q['price'], q)} ({_pct(q['pct'])})"
                                                for q in movers) + "."
        if len(movers) >= 3:
            out += (f" Best: {_short(movers[0]['name'])} {_pct(movers[0]['pct'])}; "
                    f"worst: {_short(movers[-1]['name'])} {_pct(movers[-1]['pct'])}.")
    return out


RANGES = {"week": "5d", "5d": "5d", "1w": "5d", "month": "1mo", "1m": "1mo", "1mo": "1mo", "3 months": "3mo",
          "3m": "3mo", "quarter": "3mo", "6 months": "6mo", "6m": "6mo", "half year": "6mo", "year": "1y", "1y": "1y",
          "12 months": "1y", "2 years": "2y", "2y": "2y", "5 years": "5y", "5y": "5y", "ytd": "ytd",
          "this year": "ytd", "max": "max", "all": "max", "ever": "max"}


def _range(period: str) -> str:
    """'this year', 'last 6 months', '2 weeks', '3y' -> a Yahoo range."""
    key = re.sub(r"^(?:the\s+)?(?:last|past|over the last)\s+", "", (period or "year").lower().strip())
    if key in RANGES:
        return RANGES[key]
    words = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "ten": 10}
    m = re.fullmatch(r"(\d+|a|an|one|two|three|four|five|six|ten)\s*(d|days?|w|weeks?|m|mo|months?|y|years?)", key)
    if not m:
        return RANGES.get(key.rstrip("s"), "1y")
    n = int(m.group(1)) if m.group(1).isdigit() else words[m.group(1)]
    unit = m.group(2)[0]
    days = n * {"d": 1, "w": 7, "m": 30, "y": 365}[unit]
    for limit, rng in ((5, "5d"), (31, "1mo"), (92, "3mo"), (183, "6mo"), (366, "1y"), (731, "2y"), (1830, "5y"),
                       (3660, "10y")):
        if days <= limit:
            return rng
    return "max"


def history(symbol: str, period: str = "", exchange: str = "") -> str:
    sym, name = resolve(symbol, exchange)
    rng = _range(period)
    step = "1wk" if rng in ("2y", "5y", "10y", "max") else "1d"
    data = _get(CHART.format(sym=urllib.parse.quote(sym, safe=".-="), rng=rng, step=step))
    try:
        res = data["chart"]["result"][0]
        stamps, closes = res["timestamp"], res["indicators"]["quote"][0]["close"]
        meta = res["meta"]
        cur = meta.get("currency") or ""
    except (KeyError, IndexError, TypeError):
        raise MarketError(f"no price history for {sym}") from None
    scale = 0.01 if cur == "GBp" else 1.0
    cur = "GBP" if cur == "GBp" else cur
    pts = [(t, c * scale) for t, c in zip(stamps, closes) if c is not None]
    last_t, last_p = meta.get("regularMarketTime") or 0, meta.get("regularMarketPrice")
    if pts and last_p and last_t - pts[-1][0] > 12 * 3600:   # today's bar isn't in the daily series yet
        pts.append((last_t, last_p * scale))
    q = {"sym": sym, "cur": cur, "type": (meta.get("instrumentType") or "").upper()}
    if len(pts) < 2:
        raise MarketError(f"not enough price history for {sym}")
    (t0, first), (t1, last) = pts[0], pts[-1]
    hi = max(pts, key=lambda p: p[1])
    lo = min(pts, key=lambda p: p[1])

    def day(t):
        return _dt.datetime.fromtimestamp(t).strftime("%d %b %Y")
    change = (last - first) / first * 100
    return (f"{_short(name)} ({sym}) from {day(t0)} to {day(t1)}: {_amt(first, q)} → {_amt(last, q)} "
            f"({_pct(change)}). Highest close {_amt(hi[1], q)} on {day(hi[0])}; lowest {_amt(lo[1], q)} on "
            f"{day(lo[0])}. Past moves don't predict future ones.")


def watchlist(action: str, symbol: str = "", exchange: str = "") -> str:
    with _lock:
        d = _load()
        if action == "watch_add":
            added = []
            for n in _many(symbol):
                sym, name = resolve(n, exchange)
                if sym not in d["watch"]:
                    if len(d["watch"]) >= MAX_WATCH:
                        return f"The watchlist is full ({MAX_WATCH}). Remove something first."
                    d["watch"].append(sym)
                d["names"][sym] = name
                added.append(f"{_short(name)} ({sym})")
            _save(d)
            return ("Added to your watchlist: " + ", ".join(added) + ".") if added else "Which share should I add?"
        if action == "watch_remove":
            gone = []
            for n in _many(symbol):
                sym = _find_kept(n, d["watch"], d["names"], exchange)
                if sym:
                    d["watch"].remove(sym)
                    gone.append(_short(d["names"].get(sym, sym)))
            _save(d)
            return ("Removed from your watchlist: " + ", ".join(gone) + ".") if gone else "That isn't on your watchlist."
    if not d["watch"]:
        return "Your watchlist is empty. Say 'add Reliance to my watchlist'."
    got = quotes(d["watch"])
    return "Your watchlist:\n" + "\n".join(
        describe(got[s], full=False) if isinstance(got.get(s), dict) else f"{s}: price unavailable"
        for s in d["watch"])


def _find_kept(text: str, syms, names: dict, exchange: str = "") -> str | None:
    """A symbol already in a list, matched by symbol, name words or a fresh lookup."""
    t = (text or "").strip().lower()
    for s in syms:
        if t in (s.lower(), s.split(".")[0].lower()) or (t and t in names.get(s, "").lower()):
            return s
    try:
        sym, _ = resolve(text, exchange)
    except MarketError:
        return None
    return sym if sym in syms else None


# ---------------------------------------------------------------- price alerts
def alerts(action: str, symbol: str = "", exchange: str = "", price: float = 0, percent: float = 0,
           call: bool = False, which: str = "") -> str:
    with _lock:
        d = _load()
        if action == "alert_add":
            sym, name = resolve(symbol, exchange)
            q = quote(sym, fresh=True)
            now = q["price"]
            if percent:
                target = now * (1 + float(percent) / 100)
            elif price:
                target = float(price)
            else:
                return "At what price (or by what percent) should I tell you?"
            if abs(target - now) < 1e-9:
                return f"{_short(name)} is already at {money(now, q['cur'])}."
            op = ">=" if target > now else "<="
            a = {"id": d["next_alert"], "sym": sym, "name": name, "op": op, "price": round(target, 4),
                 "cur": q["cur"], "set_at": now, "since": time.strftime("%Y-%m-%d %H:%M"), "call": bool(call)}
            d["next_alert"] += 1
            d["alerts"].append(a)
            _save(d)
            _wake.set()
            start()
            return (f"Alert #{a['id']} set: I'll tell you when {_short(name)} goes "
                    f"{'above' if op == '>=' else 'below'} {money(target, q['cur'])} (now {money(now, q['cur'])})"
                    + (", and call your phone" if call else "") + ". I check every minute while its market is open.")
        if action == "alert_remove":
            w = (which or symbol or "").strip().lower()
            if w in ("all", "every", "everything"):
                n = len(d["alerts"])
                d["alerts"] = []
                _save(d)
                return f"Removed all {n} price alerts." if n else "There were no price alerts."
            m = re.search(r"\d+", w)
            keep = []
            gone = []
            for a in d["alerts"]:
                hit = (m and a["id"] == int(m.group())) or (not m and w and (
                    w in a["name"].lower() or w in a["sym"].lower()))
                (gone if hit else keep).append(a)
            d["alerts"] = keep
            _save(d)
            return (f"Removed {len(gone)} alert{'s' if len(gone) != 1 else ''}: " + ", ".join(
                f"#{a['id']} {_short(a['name'])}" for a in gone) + ".") if gone else "No alert matches that."
    if not d["alerts"]:
        return "No price alerts are set."
    return "Price alerts:\n" + "\n".join(
        f"#{a['id']} {_short(a['name'])} {'above' if a['op'] == '>=' else 'below'} {money(a['price'], a['cur'])} "
        f"(set at {money(a['set_at'], a['cur'])}, {a['since']}){' + phone call' if a.get('call') else ''}"
        for a in d["alerts"])


def start():
    """The alert checker (a thread that sleeps while there are no alerts)."""
    global _started
    with _lock:
        if _started:
            return
        _started = True
    threading.Thread(target=_alert_loop, name="market-alerts", daemon=True).start()


def _alert_loop():
    due: dict[str, float] = {}
    while True:
        with _lock:
            pending = list(_load()["alerts"])
        if not pending:
            _wake.wait(3600)
            _wake.clear()
            continue
        now = time.time()
        for sym in {a["sym"] for a in pending}:
            if due.get(sym, 0) > now:
                continue
            try:
                q = quote(sym, fresh=True)
            except Exception as e:
                log.info("market alerts: %s unavailable (%s)", sym, e)
                due[sym] = now + 300
                continue
            due[sym] = now + (OPEN_EVERY if q["open"] else CLOSED_EVERY)
            for a in [a for a in pending if a["sym"] == sym]:
                hit = q["price"] >= a["price"] if a["op"] == ">=" else q["price"] <= a["price"]
                if hit:
                    _fire(a, q)
        _wake.wait(30)
        _wake.clear()


def _fire(a: dict, q: dict):
    with _lock:
        d = _load()
        if not any(x["id"] == a["id"] for x in d["alerts"]):
            return
        d["alerts"] = [x for x in d["alerts"] if x["id"] != a["id"]]
        _save(d)
    text = (f"{_short(a['name'])} is at {money(q['price'], q['cur'])}: it went "
            f"{'above' if a['op'] == '>=' else 'below'} your {money(a['price'], a['cur'])} alert "
            f"({_pct(q['pct'])} today).")
    log.info("market alert #%d fired (%s)", a["id"], a["sym"])
    try:
        ALERT(text)
    except Exception:
        log.exception("market alert")
    if a.get("call"):
        try:
            import callme
            callme.call_now("Price alert. " + text)
        except Exception:
            log.exception("market alert call")


# ---------------------------------------------------------------- your own holdings (typed in, any broker)
def holdings(action: str, symbol: str = "", exchange: str = "", quantity: float = 0, avg_price: float = 0) -> str:
    with _lock:
        d = _load()
        h = d["holdings"]
        if action == "holding_add":
            sym, name = resolve(symbol, exchange)
            qty = float(quantity or 0)
            if qty <= 0:
                return "How many shares do you own?"
            q = quote(sym)
            if not avg_price:
                avg_price = q["price"]
            old = h.get(sym)
            if old:
                total = old["qty"] + qty
                old["avg"] = (old["qty"] * old["avg"] + qty * float(avg_price)) / total
                old["qty"] = total
            else:
                h[sym] = {"qty": qty, "avg": float(avg_price), "name": name, "cur": q["cur"] or HOME}
            _save(d)
            p = h[sym]
            return (f"Noted: you hold {p['qty']:g} {_short(name)} at an average of {money(p['avg'], p.get('cur'))}. "
                    "This is only a record on the laptop; it doesn't buy anything.")
        if action == "holding_remove":
            sym = _find_kept(symbol, list(h), {k: v["name"] for k, v in h.items()}, exchange)
            if not sym:
                return "That isn't in your holdings."
            if quantity and quantity < h[sym]["qty"]:
                h[sym]["qty"] -= float(quantity)
                _save(d)
                return f"Now {h[sym]['qty']:g} {_short(h[sym]['name'])} in your holdings."
            name = h.pop(sym)["name"]
            _save(d)
            return f"Removed {_short(name)} from your holdings."
    if not h:
        return ("No holdings recorded. Tell me what you own, like 'I own 10 TCS at 3400' "
                "(or say 'connect Upstox' to read them from your broker).")
    return _valuation({s: (p["qty"], p["avg"], p["name"], p.get("cur") or HOME) for s, p in h.items()},
                      "Your portfolio (in " + HOME + ")")


def _valuation(pos: dict[str, tuple[float, float, str, str]], title: str, cash: float | None = None,
               start_value: float = 0) -> str:
    """pos: symbol -> (quantity, average price, name, the average price's currency). Totals in the home currency."""
    got = quotes(list(pos))
    lines, value, cost, day = [], 0.0, 0.0, 0.0
    for s, (qty, avg, name, cur) in pos.items():
        q = got.get(s)
        try:
            paid = fx(cur)
        except MarketError:
            paid = 1.0
        if not isinstance(q, dict):
            lines.append(f"{_short(name)}: {qty:g} @ {money(avg, cur)} (price unavailable)")
            value += qty * avg * paid
            cost += qty * avg * paid
            continue
        rate = fx(q["cur"]) if q["cur"] and q["cur"] != HOME else 1.0
        now = q["price"] * rate
        v, c = qty * now, qty * avg * paid
        value, cost, day = value + v, cost + c, day + qty * q["change"] * rate
        lines.append(f"{_short(name)}: {qty:g} @ {money(avg, cur)} → {_amt(q['price'], q)}, value {money(v)}, "
                     f"P&L {money(v - c)} ({_pct((v - c) / c * 100 if c else 0)}), today {_pct(q['pct'])}")
    out = f"{title}:\n" + "\n".join(lines)
    out += (f"\nInvested {money(cost)}, now {money(value)}: overall {money(value - cost)} "
            f"({_pct((value - cost) / cost * 100 if cost else 0)}); today {money(day)}.")
    if cash is not None:
        equity = cash + value
        out += f"\nCash {money(cash)}; total {money(equity)}"
        if start_value:
            out += f" vs {money(start_value)} at the start ({_pct((equity - start_value) / start_value * 100)})"
        out += "."
    return out


# ---------------------------------------------------------------- paper trading (pretend money, real prices)
def _paper(d: dict) -> dict:
    p = d.get("paper")
    if not p:
        p = d["paper"] = {"cash": PAPER_CASH, "start": PAPER_CASH, "since": time.strftime("%Y-%m-%d"),
                          "positions": {}, "trades": [], "next": 1, "realised": 0.0}
    return p


def paper_trade(action: str = "portfolio", symbol: str = "", quantity: float = 0, amount: float = 0,
                exchange: str = "") -> str:
    action = (action or "portfolio").lower().strip()
    try:
        if action in ("buy", "sell"):
            return _paper_order(action, symbol, quantity, amount, exchange)
        with _lock:
            d = _load()
            p = _paper(d)
            if action == "history":
                if not p["trades"]:
                    return "No paper trades yet. Say 'paper trade: buy 5 Reliance'."
                return "Recent paper trades:\n" + "\n".join(
                    f"#{t['id']} {t['when']} {t['side'].upper()} {t['qty']:g} {_short(t['name'])} @ {money(t['price'])}"
                    f" = {money(t['value'])}" + (f", P&L {money(t['pnl'])}" if t.get("pnl") is not None else "")
                    for t in p["trades"][-12:])
            if action == "reset":
                if p["trades"]:
                    import safety
                    if not safety.confirm(f"Reset the paper trading account? Its {len(p['trades'])} trades and "
                                          f"{len(p['positions'])} positions are wiped and cash goes back to "
                                          f"{money(PAPER_CASH)}."):
                        return "Left the paper account as it was."
                d.pop("paper", None)
                _paper(d)
                _save(d)
                return f"Paper account reset: {money(PAPER_CASH)} of pretend cash, no positions."
            _save(d)
        if action in ("portfolio", "status", "positions"):
            if not p["positions"]:
                return (f"Paper account: {money(p['cash'])} cash, no positions (started {p['since']} with "
                        f"{money(p['start'])}; realised P&L {money(p.get('realised', 0))}). Pretend money, real prices.")
            return _valuation({s: (x["qty"], x["avg"], x["name"], HOME) for s, x in p["positions"].items()},
                              "Paper portfolio (pretend money)", cash=p["cash"], start_value=p["start"]) + \
                f"\nRealised P&L so far {money(p.get('realised', 0))}."
        return f"Unknown paper trading action '{action}'."
    except MarketError as e:
        return str(e) if str(e).endswith((".", "?")) else f"Market data: {e}."


def _paper_order(side: str, symbol: str, quantity: float, amount: float, exchange: str) -> str:
    sym, name = resolve(symbol, exchange)
    q = quote(sym, fresh=True)
    if q["type"] in NOT_TRADABLE or sym.startswith("^"):
        return f"{_short(name)} is an index or rate, not something you can buy. Try an ETF that tracks it."
    rate = fx(q["cur"])
    price = q["price"] * rate
    with _lock:
        d = _load()
        p = _paper(d)
        held = p["positions"].get(sym)
        if side == "buy":
            qty = int(quantity) if quantity else int((amount or 0) // price) if amount else 0
            if qty <= 0:
                if amount:
                    return f"{money(amount)} isn't enough for one share of {_short(name)} ({money(price)})."
                return "How many shares (or how much money) should I buy?"
            cost = qty * price
            if cost > p["cash"] + 1e-6:
                can = int(p["cash"] // price)
                return (f"Not enough pretend cash: {qty} {_short(name)} costs {money(cost)} and you have "
                        f"{money(p['cash'])} (enough for {can}).")
            p["cash"] -= cost
            if held:
                held["avg"] = (held["qty"] * held["avg"] + cost) / (held["qty"] + qty)
                held["qty"] += qty
            else:
                p["positions"][sym] = {"qty": qty, "avg": price, "name": name}
            pnl = None
        else:
            if not held:
                return f"You don't hold {_short(name)} in the paper account."
            qty = held["qty"] if not quantity or quantity >= held["qty"] else int(quantity)
            if qty <= 0:
                return "How many shares should I sell?"
            pnl = (price - held["avg"]) * qty
            p["cash"] += qty * price
            p["realised"] = p.get("realised", 0.0) + pnl
            held["qty"] -= qty
            if held["qty"] <= 0:
                p["positions"].pop(sym)
        t = {"id": p["next"], "when": time.strftime("%Y-%m-%d %H:%M"), "side": side, "sym": sym, "name": name,
             "qty": qty, "price": round(price, 4), "value": round(qty * price, 2), "cur": q["cur"]}
        if pnl is not None:
            t["pnl"] = round(pnl, 2)
        p["next"] += 1
        p["trades"] = (p["trades"] + [t])[-500:]
        _save(d)
    note = "" if q["open"] else " The market is closed, so that used the last traded price."
    fx_note = f" (at {money(q['price'], q['cur'])} × {rate:.2f})" if q["cur"] and q["cur"] != HOME else ""
    if side == "buy":
        return (f"Paper trade #{t['id']}: bought {qty} {_short(name)} at {money(price)}{fx_note} = {money(qty * price)}. "
                f"Pretend cash left {money(p['cash'])}.{note}")
    return (f"Paper trade #{t['id']}: sold {qty} {_short(name)} at {money(price)}{fx_note} = {money(qty * price)}, "
            f"{'profit' if pnl >= 0 else 'loss'} {money(abs(pnl))}. Pretend cash now {money(p['cash'])}.{note}")


# ---------------------------------------------------------------- the holo desk's markets panel
def desk() -> dict:
    """Indices, the watchlist and the paper account, for the holo desk (cached prices; a few seconds at most)."""
    d = _load()
    watch = d["watch"][:8]
    syms = [s for _, s in INDICES] + [s for s in watch if s not in dict(INDICES).values()]
    paper = d.get("paper") or {}
    syms += [s for s in paper.get("positions", {}) if s not in syms]
    got = quotes(syms)
    rows, open_now = [], False

    def row(label, s):
        q = got.get(s)
        if isinstance(q, dict):
            rows.append({"n": label, "p": round(q["price"], 2), "c": q["cur"], "pct": round(q["pct"], 2),
                         "w": label not in dict(INDICES)})
            return q
    for label, s in INDICES:
        q = row(label, s)
        open_now = open_now or bool(q and q["open"])
    for s in watch:
        if s not in dict(INDICES).values():
            row(s.split(".")[0].lstrip("^")[:12], s)
    out = {"rows": rows, "open": open_now, "alerts": len(d["alerts"])}
    if paper.get("positions") or paper.get("trades"):
        value = 0.0
        for s, x in paper.get("positions", {}).items():
            q = got.get(s)
            value += x["qty"] * (q["price"] * fx(q["cur"]) if isinstance(q, dict) else x["avg"])
        equity = paper["cash"] + value
        out["paper"] = {"equity": round(equity, 2),
                        "pct": round((equity - paper["start"]) / paper["start"] * 100, 2) + 0.0}
    return out
