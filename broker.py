"""Real share orders and your real portfolio through Upstox (its trading API is free).

Set up once (about 5 minutes; see README > Markets and trading):
  1. Sign in at https://account.upstox.com/developer/apps and create an app. Redirect URL:
     http://127.0.0.1:47665/upstox  (or set UPSTOX_REDIRECT_URI to whatever you registered).
  2. Put its API key and secret in .env as UPSTOX_API_KEY and UPSTOX_API_SECRET, and restart JARVIS.
  3. Say "connect Upstox": Upstox's own sign-in page opens in your browser and you sign in there (mobile, PIN,
     OTP). JARVIS never sees your password or PIN. Upstox sign-ins last about a day, so you do this again each
     trading day; JARVIS tells you when it has run out.

Safety, whatever JARVIS_CONFIRM says:
  * Every order and every cancel is read back (what, how many, about how much) and needs your yes (spoken, clicked
    or on Telegram). No answer within two minutes means no.
  * Orders worth more than JARVIS_TRADE_MAX_VALUE (default 10,000 in your currency) are refused.
  * Only your own request can place or cancel an order: never a routine, a background job or someone else's voice.
  * Each attempt is written to data/orders.log.
  * UPSTOX_SANDBOX_TOKEN (a token from an Upstox sandbox app) sends orders to Upstox's sandbox instead: nothing
    real is bought, for trying it out.
The sign-in token is kept in data/upstox.json, encrypted with your Windows login (DPAPI).
JARVIS places what you ask for; it doesn't decide what to buy or sell.
"""
from __future__ import annotations

import base64
import gzip
import http.server
import json
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from typing import Callable

from settings import DATA, env, log, read_json, write_json

API = "https://api.upstox.com"
HFT = "https://api-hft.upstox.com"
SANDBOX = "https://api-sandbox.upstox.com"
AUTH_URL = API + "/v2/login/authorization/dialog"
TOKEN_URL = API + "/v2/login/authorization/token"
BOD_URL = "https://assets.upstox.com/market-quote/instruments/exchange/{ex}.json.gz"
KEY, SECRET = env("UPSTOX_API_KEY"), env("UPSTOX_API_SECRET")
REDIRECT = env("UPSTOX_REDIRECT_URI", "http://127.0.0.1:47665/upstox")
SANDBOX_TOKEN = env("UPSTOX_SANDBOX_TOKEN")
MAX_VALUE = float(env("JARVIS_TRADE_MAX_VALUE", "10000") or 10000)
TOKEN_FILE = DATA / "upstox.json"
ORDER_LOG = DATA / "orders.log"
BOD_FILE = DATA / "upstox_{ex}.json"
SETUP_HINT = ("Upstox isn't set up yet. Once: create a free app at account.upstox.com/developer/apps with the "
              f"redirect URL {REDIRECT}, put its key and secret in .env as UPSTOX_API_KEY and UPSTOX_API_SECRET, "
              "restart JARVIS, then say 'connect Upstox'. (README > Markets and trading.)")
EXPIRED = "Your Upstox sign-in has run out (they last about a day). Say 'connect Upstox' to sign in again."
ORDER_TYPES = {"MARKET", "LIMIT", "SL", "SL-M"}
OPEN_STATES = {"open", "trigger pending", "after market order req received", "put order req received",
               "validation pending", "open pending", "modify pending", "modified"}
SIGN = {"INR": "₹"}

_lock = threading.Lock()
_pending: dict = {}           # a sign-in waiting in the browser


class BrokerError(RuntimeError):
    pass


# ---------------------------------------------------------------- the sign-in token (encrypted with the Windows login)
def _protect(data: bytes) -> str:
    import win32crypt
    return base64.b64encode(win32crypt.CryptProtectData(data, "JARVIS Upstox sign-in", None, None, None, 0)).decode()


def _unprotect(blob: str) -> bytes:
    import win32crypt
    return win32crypt.CryptUnprotectData(base64.b64decode(blob), None, None, None, 0)[1]


def _state() -> dict:
    return read_json(TOKEN_FILE, {})


def _token() -> str:
    st = _state()
    if not st.get("token"):
        raise BrokerError(SETUP_HINT if not (KEY and SECRET) else "Upstox isn't connected. Say 'connect Upstox'.")
    if st.get("expired"):
        raise BrokerError(EXPIRED)
    try:
        return _unprotect(st["token"]).decode()
    except Exception:
        raise BrokerError("The saved Upstox sign-in can't be read on this account. Say 'connect Upstox'.") from None


def _mark_expired():
    st = _state()
    if st.get("token") and not st.get("expired"):
        st["expired"] = True
        write_json(TOKEN_FILE, st)


def connected() -> bool:
    st = _state()
    return bool(st.get("token") and not st.get("expired"))


# ---------------------------------------------------------------- talking to Upstox
def _http(method: str, url: str, body: bytes | None, headers: dict, timeout: float) -> tuple[int, bytes]:
    """One HTTP call: (status, body). Kept separate so tests can replace it."""
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(20_000_000)
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def _request(method: str, url: str, *, params: dict | None = None, json_body: dict | None = None,
             form: dict | None = None, token: str | None = None, timeout: float = 20) -> dict:
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    headers = {"Accept": "application/json", "User-Agent": "JARVIS"}
    body = None
    if json_body is not None:
        body = json.dumps(json_body).encode()
        headers["Content-Type"] = "application/json"
    elif form is not None:
        body = urllib.parse.urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        status, raw = _http(method, url, body, headers, timeout)
    except OSError as e:
        raise BrokerError(f"Couldn't reach Upstox ({type(e).__name__}).") from None
    try:
        out = json.loads(raw or b"{}")
    except ValueError:
        out = {}
    if status == 401:
        raise BrokerError("unauthorized")
    if status >= 400 or (isinstance(out, dict) and out.get("status") == "error"):
        errs = out.get("errors") if isinstance(out, dict) else None
        msg = "; ".join(e.get("message", "") for e in errs if isinstance(e, dict)) if errs else ""
        raise BrokerError(f"Upstox said: {msg or f'error {status}'}")
    return out if isinstance(out, dict) else {"data": out}


def _api(method: str, url: str, **kw) -> dict:
    """A call as the signed-in user; a 401 means the day's sign-in has run out."""
    try:
        return _request(method, url, token=_token(), **kw)
    except BrokerError as e:
        if str(e) == "unauthorized":
            _mark_expired()
            raise BrokerError(EXPIRED) from None
        raise


# ---------------------------------------------------------------- signing in (Upstox's page in the browser)
def start_sign_in(notify: Callable[[str], None], open_url: Callable[[str], object] = webbrowser.open,
                  timeout: float = 300) -> str:
    if not (KEY and SECRET):
        return SETUP_HINT
    target = urllib.parse.urlparse(REDIRECT)
    if target.hostname not in ("127.0.0.1", "localhost") or not target.port:
        return ("UPSTOX_REDIRECT_URI must be a local address with a port, like http://127.0.0.1:47665/upstox "
                "(and the same URL in your Upstox app).")
    with _lock:
        if _pending.get("deadline", 0) > time.time():
            open_url(_pending["url"])
            _pending["deadline"] = time.time() + timeout
            return "The Upstox sign-in page is already waiting; I've opened it again."
        state = secrets.token_urlsafe(24)
        url = AUTH_URL + "?" + urllib.parse.urlencode({"response_type": "code", "client_id": KEY,
                                                       "redirect_uri": REDIRECT, "state": state})
        got: dict = {}

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                parts = urllib.parse.urlparse(self.path)
                q = urllib.parse.parse_qs(parts.query)
                if parts.path.rstrip("/") != (target.path or "/").rstrip("/") or "state" not in q:
                    self.send_response(404)
                    self.end_headers()
                    return
                ok = q["state"][0] == state and "code" in q
                if q["state"][0] == state:
                    got.update({k: v[0] for k, v in q.items()})
                text = ("JARVIS is connected to Upstox. You can close this tab." if ok else
                        "Sign-in didn't finish. You can close this tab and ask JARVIS to try again.")
                page = (f"<html><body style='font-family:Segoe UI,sans-serif;background:#0b0f14;color:#f3c66b;"
                        f"display:flex;align-items:center;justify-content:center;height:90vh'><h2>{text}</h2>"
                        f"</body></html>").encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(page)))
                self.end_headers()
                self.wfile.write(page)

            def log_message(self, *args):
                pass

        try:
            server = http.server.HTTPServer(("127.0.0.1", target.port), Handler)
        except OSError:
            return (f"Port {target.port} is busy, so the Upstox sign-in can't come back to JARVIS. Close what uses "
                    "it, or pick another port in UPSTOX_REDIRECT_URI (and in your Upstox app).")
        server.timeout = 1
        _pending.update(url=url, deadline=time.time() + timeout)

    def wait():
        try:
            while not got and time.time() < _pending.get("deadline", 0):
                server.handle_request()
        finally:
            server.server_close()
            _pending.clear()
        notify(_finish(got))

    threading.Thread(target=wait, name="upstox-sign-in", daemon=True).start()
    open_url(url)
    return ("I've opened Upstox's sign-in page in your browser. Sign in there (JARVIS never sees your password or "
            "PIN) and I'll tell you when it's connected.")


def _finish(got: dict) -> str:
    if not got:
        return "Upstox sign-in timed out (nobody finished it in the browser). Ask me again when you're ready."
    if "code" not in got:
        return f"Upstox sign-in didn't finish ({got.get('error', 'no code came back')})."
    try:
        r = _request("POST", TOKEN_URL, form={"code": got["code"], "client_id": KEY, "client_secret": SECRET,
                                              "redirect_uri": REDIRECT, "grant_type": "authorization_code"})
    except BrokerError as e:
        return f"Upstox sign-in failed: {e}"
    token = r.get("access_token") or (r.get("data") or {}).get("access_token")
    if not token:
        return "Upstox didn't hand over a sign-in token. Please try again."
    who = r.get("user_name") or (r.get("data") or {}).get("user_name") or ""
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    write_json(TOKEN_FILE, {"token": _protect(token.encode()), "user": who, "since": time.strftime("%Y-%m-%d %H:%M")})
    log.info("upstox: connected")
    return (f"Connected to Upstox{' as ' + who if who else ''}. I can show your holdings, positions, funds and "
            f"orders, and place orders you ask for (each one needs your yes; limit {_money(MAX_VALUE)} per order).")


def sign_out() -> str:
    st = _state()
    if not st.get("token"):
        return "Upstox isn't connected."
    try:
        _request("DELETE", API + "/v2/logout", token=_unprotect(st["token"]).decode())
    except Exception as e:
        log.info("upstox: logout call failed (%s)", e)
    TOKEN_FILE.unlink(missing_ok=True)
    return "Disconnected from Upstox and deleted the saved sign-in."


def status() -> str:
    st = _state()
    lines = []
    if not (KEY and SECRET):
        lines.append(SETUP_HINT)
    elif not st.get("token"):
        lines.append("Upstox is set up but not connected. Say 'connect Upstox'.")
    elif st.get("expired"):
        lines.append(EXPIRED)
    else:
        lines.append(f"Connected to Upstox{' as ' + st['user'] if st.get('user') else ''} since {st.get('since')}.")
    lines.append(f"Orders: each needs your yes; the limit is {_money(MAX_VALUE)} per order (JARVIS_TRADE_MAX_VALUE)."
                 + (" SANDBOX mode: orders go to Upstox's sandbox and nothing real is bought." if SANDBOX_TOKEN
                    else ""))
    return " ".join(lines)


# ---------------------------------------------------------------- words
def _money(x: float) -> str:
    sign = SIGN.get(env("JARVIS_MARKET_CURRENCY", "INR").upper(), "")
    neg = "-" if x < 0 else ""
    x = abs(x)
    return f"{neg}{sign}{x:,.0f}" if x >= 100000 else f"{neg}{sign}{x:,.2f}"


def _num(d: dict, *keys, default=0.0) -> float:
    for k in keys:
        v = d.get(k)
        if v not in (None, ""):
            try:
                return float(v)
            except (TypeError, ValueError):
                continue
    return default


def _sym(d: dict) -> str:
    return d.get("trading_symbol") or d.get("tradingsymbol") or d.get("trading_symbol_name") or "?"


# ---------------------------------------------------------------- reading the account
def funds() -> str:
    data = _api("GET", API + "/v2/user/get-funds-and-margin", params={"segment": "SEC"}).get("data") or {}
    eq = data.get("equity") or data
    return (f"Upstox funds: available {_money(_num(eq, 'available_margin'))}, used {_money(_num(eq, 'used_margin'))}"
            f", payin today {_money(_num(eq, 'payin_amount'))}.")


def holdings() -> str:
    rows = _api("GET", API + "/v2/portfolio/long-term-holdings").get("data") or []
    if not rows:
        return "No long-term holdings in your Upstox account."
    lines, value, cost, day = [], 0.0, 0.0, 0.0
    for h in rows:
        qty, avg, ltp = _num(h, "quantity"), _num(h, "average_price"), _num(h, "last_price")
        prev = _num(h, "close_price", default=ltp)
        v, c = qty * ltp, qty * avg
        value, cost, day = value + v, cost + c, day + qty * (ltp - prev)
        lines.append(f"{_sym(h)}: {qty:g} @ {_money(avg)} → {_money(ltp)}, P&L {_money(v - c)} "
                     f"({(v - c) / c * 100 if c else 0:+.2f}%)")
    return ("Upstox holdings:\n" + "\n".join(lines) +
            f"\nInvested {_money(cost)}, now {_money(value)}: {_money(value - cost)} "
            f"({(value - cost) / cost * 100 if cost else 0:+.2f}%); today {_money(day)}.")


def positions() -> str:
    rows = _api("GET", API + "/v2/portfolio/short-term-positions").get("data") or []
    if not rows:
        return "No open positions today."
    total = 0.0
    lines = []
    for p in rows:
        pnl = _num(p, "pnl", "unrealised")
        total += pnl
        lines.append(f"{_sym(p)} ({p.get('product', '')}): qty {_num(p, 'quantity'):g}, avg "
                     f"{_money(_num(p, 'average_price', 'buy_price'))}, last {_money(_num(p, 'last_price'))}, "
                     f"P&L {_money(pnl)}")
    return "Today's positions:\n" + "\n".join(lines) + f"\nTotal P&L {_money(total)}."


def _order_book() -> list[dict]:
    return _api("GET", API + "/v2/order/retrieve-all").get("data") or []


def orders() -> str:
    rows = _order_book()
    if not rows:
        return "No orders today."
    lines = []
    for o in rows[-15:]:
        price = _num(o, "average_price") or _num(o, "price")
        lines.append(f"{o.get('order_id')}: {o.get('transaction_type', '')} {_num(o, 'quantity'):g} {_sym(o)} "
                     f"{o.get('order_type', '')}{' @ ' + _money(price) if price else ''} — {o.get('status', '?')}"
                     + (f" ({o['status_message']})" if o.get("status_message") else ""))
    return "Today's Upstox orders:\n" + "\n".join(lines)


# ---------------------------------------------------------------- which instrument
def instrument(text: str, exchange: str = "NSE") -> dict:
    """'reliance' -> {"key": "NSE_EQ|INE002A01018", "symbol": "RELIANCE", "name": ..., "lot": 1, "yahoo": ...}."""
    import market
    ex = (exchange or "NSE").upper()
    ex = "BSE" if ex == "BSE" else "NSE"
    yahoo, name = market.resolve(text, ex)
    if yahoo.startswith("^") or not re.search(r"\.(NS|BO)$", yahoo):
        raise BrokerError(f"{name} ({yahoo}) isn't an Indian share I can order through Upstox.")
    ticker = yahoo.rsplit(".", 1)[0]
    found: list[dict] = []
    if connected():
        try:
            out = _api("GET", API + "/v2/instruments/search",
                       params={"query": ticker, "exchanges": ex, "segments": "EQ", "records": 10})
            data = out.get("data") or []
            found = data if isinstance(data, list) else data.get("instruments") or data.get("results") or []
        except BrokerError as e:
            if str(e) == EXPIRED:
                raise
            log.info("upstox: instrument search failed (%s); using the daily list", e)
    match = next((f for f in found if (f.get("trading_symbol") or "").upper() == ticker.upper()), None)
    if not match:   # not signed in (sandbox), or the search API didn't know it: Upstox's public daily list
        found = _bod_lookup(ticker, ex)
        match = next((f for f in found if (f.get("trading_symbol") or "").upper() == ticker.upper()), None)
    if not match:
        raise BrokerError(f"I couldn't find {ticker} on {ex} at Upstox.")
    return {"key": match["instrument_key"], "symbol": match.get("trading_symbol", ticker),
            "name": match.get("name") or name, "lot": int(_num(match, "lot_size", default=1) or 1), "yahoo": yahoo,
            "exchange": ex}


def _bod_lookup(ticker: str, ex: str) -> list[dict]:
    """Upstox's daily instrument list (equities only, kept for a day) when the search API isn't available."""
    path = DATA / BOD_FILE.name.format(ex=ex.lower())
    cached = read_json(path, {})
    if cached.get("day") != time.strftime("%Y-%m-%d"):
        status, raw = _http("GET", BOD_URL.format(ex=ex), None, {"User-Agent": "JARVIS"}, 60)
        if status != 200:
            raise BrokerError(f"Couldn't get Upstox's instrument list ({status}).")
        rows = json.loads(gzip.decompress(raw))
        keep = {r["trading_symbol"].upper(): {"instrument_key": r["instrument_key"],
                                              "trading_symbol": r["trading_symbol"], "name": r.get("name", ""),
                                              "lot_size": r.get("lot_size", 1)}
                for r in rows if r.get("segment") == f"{ex}_EQ" and r.get("trading_symbol")}
        cached = {"day": time.strftime("%Y-%m-%d"), "rows": keep}
        write_json(path, cached)
    hit = cached.get("rows", {}).get(ticker.upper())
    return [hit] if hit else []


def _last_price(inst: dict) -> float:
    if connected():
        try:
            data = _api("GET", API + "/v2/market-quote/ltp", params={"instrument_key": inst["key"]}).get("data") or {}
            for v in data.values():
                if isinstance(v, dict) and v.get("last_price"):
                    return float(v["last_price"])
        except BrokerError as e:
            log.info("upstox: last price unavailable (%s); using the public price", e)
    import market
    return float(market.quote(inst["yahoo"], fresh=True)["price"])


# ---------------------------------------------------------------- orders (always read back and confirmed)
def _record(entry: dict):
    ORDER_LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(ORDER_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps({"time": time.strftime("%Y-%m-%d %H:%M:%S"), **entry}, ensure_ascii=False) + "\n")


def _order_token() -> tuple[str, str, str]:
    """(base URL, token, label) for placing orders: the sandbox when UPSTOX_SANDBOX_TOKEN is set."""
    if SANDBOX_TOKEN:
        return SANDBOX, SANDBOX_TOKEN, " (SANDBOX: pretend, nothing real is bought)"
    return HFT, _token(), ""


def place_order(symbol: str, side: str, quantity: float, order_type: str = "MARKET", price: float = 0,
                trigger_price: float = 0, product: str = "D", exchange: str = "NSE", amo: bool = False) -> str:
    side = (side or "").upper().strip()
    if side not in ("BUY", "SELL"):
        return "Buy or sell?"
    qty = int(quantity or 0)
    if qty <= 0 or qty != float(quantity or 0):
        return "How many shares? (A whole number.)"
    order_type = (order_type or "MARKET").upper().replace("_", "-").replace("SLM", "SL-M")
    if order_type not in ORDER_TYPES:
        return "Order type must be market, limit, SL or SL-M."
    if order_type in ("LIMIT", "SL") and not price:
        return f"A {order_type.lower()} order needs a price."
    if order_type in ("SL", "SL-M") and not trigger_price:
        return "A stop-loss order needs a trigger price."
    product = {"DELIVERY": "D", "CNC": "D", "D": "D", "INTRADAY": "I", "MIS": "I", "I": "I"}.get(
        (product or "D").upper().strip())
    if not product:
        return "Product must be delivery or intraday."
    base, token, label = _order_token()
    inst = instrument(symbol, exchange)
    if qty % inst["lot"]:
        return f"{inst['symbol']} trades in lots of {inst['lot']}."
    ltp = _last_price(inst)
    each = price if order_type in ("LIMIT", "SL") else ltp
    value = each * qty
    if value > MAX_VALUE:
        _record({"action": "refused", "side": side, "symbol": inst["symbol"], "qty": qty, "value": round(value, 2),
                 "why": "over limit"})
        return (f"Not placed: {qty} {inst['symbol']} is about {_money(value)}, over your {_money(MAX_VALUE)} "
                "per-order limit (JARVIS_TRADE_MAX_VALUE in .env).")
    import market
    try:
        is_open = market.quote(inst["yahoo"])["open"]
    except Exception:
        is_open = True
    if not is_open and not amo:
        return (f"The market is closed now ({inst['symbol']} last {_money(ltp)}). Say 'place it as an after-market "
                "order' to queue it for the next session, or ask again when the market opens.")
    how = {"MARKET": "at the market price", "LIMIT": f"at a limit of {_money(price)}",
           "SL": f"stop-loss: trigger {_money(trigger_price)}, limit {_money(price)}",
           "SL-M": f"stop-loss market: trigger {_money(trigger_price)}"}[order_type]
    readback = (f"REAL ORDER with Upstox{label}: {side} {qty} {inst['symbol']} ({inst['name']}, {inst['exchange']}) "
                f"{how}, about {_money(value)} ({_money(each)} each), "
                f"{'delivery' if product == 'D' else 'intraday'}{', after-market' if amo else ''}. Place it?")
    import safety
    if not safety.confirm(readback):
        _record({"action": "declined", "side": side, "symbol": inst["symbol"], "qty": qty, "value": round(value, 2)})
        return "Not placed: you didn't say yes."
    body = {"quantity": qty, "product": product, "validity": "DAY", "price": float(price or 0),
            "tag": "jarvis", "instrument_token": inst["key"], "order_type": order_type, "transaction_type": side,
            "disclosed_quantity": 0, "trigger_price": float(trigger_price or 0), "is_amo": bool(amo), "slice": True}
    entry = {"action": "place", "side": side, "symbol": inst["symbol"], "qty": qty, "type": order_type,
             "price": price, "trigger": trigger_price, "product": product, "value": round(value, 2),
             "sandbox": bool(label)}
    try:
        out = _request("POST", base + "/v3/order/place", json_body=body, token=token)
    except BrokerError as e:
        msg = EXPIRED if str(e) == "unauthorized" else str(e)
        if str(e) == "unauthorized" and not label:
            _mark_expired()
        _record({**entry, "result": "failed", "error": msg})
        return f"The order wasn't placed. {msg}"
    data = out.get("data") or {}
    ids = data.get("order_ids") or ([data["order_id"]] if data.get("order_id") else [])
    _record({**entry, "result": "placed", "order_ids": ids})
    log.info("upstox: order placed (%s %d %s)", side, qty, inst["symbol"])
    return (f"Order sent to Upstox{label}: {side} {qty} {inst['symbol']} {how}. Order id "
            f"{', '.join(ids) or 'not given'}. Say 'show my orders' to see whether it filled.")


def cancel_order(order_id: str = "last") -> str:
    base, token, label = _order_token()
    oid = (order_id or "last").strip()
    target = None
    if label:   # the sandbox has no order book to look in
        if oid.lower() in ("", "last", "latest"):
            return "In sandbox mode, tell me the order id to cancel."
    else:
        book = _order_book()
        live = [o for o in book if (o.get("status") or "").lower() in OPEN_STATES]
        if oid.lower() in ("", "last", "latest"):
            target = live[-1] if live else None
            if not target:
                return "There's no open order to cancel."
            oid = target["order_id"]
        else:
            target = next((o for o in book if str(o.get("order_id")) == oid), None)
            if target and (target.get("status") or "").lower() not in OPEN_STATES:
                return f"Order {oid} is already {target.get('status')}."
    what = (f"{target.get('transaction_type', '')} {_num(target, 'quantity'):g} {_sym(target)}" if target
            else f"order {oid}")
    import safety
    if not safety.confirm(f"Cancel the Upstox{label} order: {what} (order id {oid})?"):
        return "Left the order as it is."
    try:
        _request("DELETE", base + "/v3/order/cancel", params={"order_id": oid}, token=token)
    except BrokerError as e:
        msg = EXPIRED if str(e) == "unauthorized" else str(e)
        _record({"action": "cancel", "order_id": oid, "result": "failed", "error": msg})
        return f"Couldn't cancel it. {msg}"
    _record({"action": "cancel", "order_id": oid, "result": "sent", "sandbox": bool(label)})
    return f"Cancel request sent for {what}."


# ---------------------------------------------------------------- the tool
def broker(action: str = "status", symbol: str = "", side: str = "", quantity: float = 0,
           order_type: str = "MARKET", price: float = 0, trigger_price: float = 0, product: str = "delivery",
           exchange: str = "NSE", after_market: bool = False, order_id: str = "") -> str:
    action = (action or "status").lower().strip()
    try:
        if action == "connect":
            import tools
            note = tools.NOTIFY or (lambda m: log.info("upstox: %s", m))
            return start_sign_in(note)
        if action == "disconnect":
            return sign_out()
        if action == "status":
            return status()
        if action == "funds":
            return funds()
        if action == "holdings":
            return holdings()
        if action == "positions":
            return positions()
        if action == "orders":
            return orders()
        if action in ("place_order", "buy", "sell"):
            return place_order(symbol, side or action, quantity, order_type, price, trigger_price, product, exchange,
                               after_market)
        if action == "cancel_order":
            return cancel_order(order_id)
        return f"Unknown broker action '{action}'."
    except BrokerError as e:
        return str(e)
    except Exception as e:
        from market import MarketError
        if isinstance(e, MarketError):
            return str(e)
        raise
