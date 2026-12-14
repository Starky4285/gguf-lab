"""Paper-trader engine.

    python -m engine.run --mode init       first run: prices, signals, empty Rs 1 lakh accounts
    python -m engine.run --mode morning    07:30  news + Word report
    python -m engine.run --mode intraday   every 30 min in market hours: prices, fills, stop-losses
    python -m engine.run --mode eod        16:15  candles, indicators, signals, bot orders, equity
    python -m engine.run --mode orders     when the app sends an order
"""
import argparse
import datetime as dt
import json
import re
import sys
import traceback

from . import news_finder as nf
from .config import (ACCOUNTS, BARS, BARS_FINAL_AFTER, BENCHMARK, BOT_MAX_POSITIONS, BOT_TRADE_AMOUNT,
                     COST_PCT, DATA, INBOX, INDICES, IST, MARKET_CLOSE, MAX_HOLD_DAYS, MIN_HOLD_FOR_EMA_EXIT,
                     STOP_ATR_MULT, WATCHLIST_CSV)
from .paper import Book, due_at_open
from .prices import many
from .signals import RULES, analyse
from .util import load, market_hours, now, parse, r2, save, session_open, stamp, today

RULE_ORDER = {"R1": 0, "R2": 1, "R3": 2}


def log(msg):
    print(f"{now():%H:%M:%S} {msg}", flush=True)


def file_key(sym: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", sym)


# ------------------------------------------------------------------------------------------------
# Watchlist and prices
# ------------------------------------------------------------------------------------------------
def display_name(stock) -> str:
    m = re.search(r'"([^"]+)"', stock.search or "")
    if stock.type in ("etf", "index") or not stock.search:
        return stock.note.split(":")[0] if stock.note else stock.symbol
    return m.group(1) if m else stock.search.split(" OR ")[0].strip()


def load_watchlist():
    return nf.load_watchlist(WATCHLIST_CSV, set(), include_inactive=False)


def write_watchlist(stocks):
    save(DATA / "watchlist.json", {"updated": stamp(), "stocks": [
        {"symbol": s.symbol, "name": display_name(s), "exchange": s.exchange, "lists": s.lists,
         "type": s.type, "yahoo": s.yahoo, "note": s.note, "file": file_key(s.symbol)} for s in stocks]})


def fetch(stocks, rng):
    tickers = {s.symbol: s.yahoo for s in stocks}
    data, errors = many(list(tickers.values()) + list(INDICES.values()), rng)
    return tickers, data, errors


def complete(bars):
    """Leave out today's candle until the session has ended."""
    t = now()
    if bars and bars[-1][0] == t.date().isoformat() and t.time() < BARS_FINAL_AFTER:
        return bars[:-1]
    return bars


def quote_of(bars):
    last = bars[-1]
    prev = bars[-2][4] if len(bars) > 1 else last[1]
    return {"ltp": last[4], "prev": prev, "chg": r2(last[4] - prev), "pct": r2(100 * (last[4] / prev - 1)) if prev else None,
            "open": last[1], "high": last[2], "low": last[3], "vol": last[5], "date": last[0]}


def build_quotes(tickers, data):
    syms = {sym: quote_of(data[tk]["bars"]) for sym, tk in tickers.items() if tk in data}
    idx = {name: quote_of(data[tk]["bars"]) for name, tk in INDICES.items() if tk in data}
    return syms, idx


def traded_today(data) -> bool:
    b = data.get(BENCHMARK)
    return bool(b) and b["bars"][-1][0] == today().isoformat()


def write_quotes(syms, idx, open_now, note=None):
    old = load(DATA / "quotes.json", {})
    merged = dict(old.get("symbols", {}))
    merged.update(syms)
    save(DATA / "quotes.json", {"updated": stamp(), "market_open": open_now, "note": note,
                                "symbols": merged, "indices": idx or old.get("indices", {})})
    return merged


def write_meta(mode, notes):
    meta = load(DATA / "meta.json", {"runs": {}})
    meta["runs"][mode] = stamp()
    meta["updated"] = stamp()
    meta["version"] = int(now().timestamp())
    meta["last_mode"] = mode
    meta["notes"] = notes[-10:]
    meta["settings"] = {"start_capital": 100000, "bot_trade_amount": BOT_TRADE_AMOUNT,
                        "bot_max_positions": BOT_MAX_POSITIONS, "cost_pct": COST_PCT,
                        "stop_atr_mult": STOP_ATR_MULT, "max_hold_days": MAX_HOLD_DAYS}
    save(DATA / "meta.json", meta)


# ------------------------------------------------------------------------------------------------
# Order handling shared by intraday and orders modes
# ------------------------------------------------------------------------------------------------
def close_out(book, sym):
    for o in book.open_orders():
        if o["symbol"] == sym and o["side"] == "SELL":
            book.cancel(o["id"], "Position already closed")


def process_open_orders(book, quotes, day):
    t = now()
    for o in book.open_orders():
        q = quotes.get(o["symbol"])
        if not q or q.get("date") != day.isoformat():
            continue                                    # no trade in this stock today (yet)
        if due_at_open(o, day):                         # placed before today's open: AMO
            if o["type"] == "MARKET":
                book.fill(o, q["open"], session_open(day))
            elif o["side"] == "BUY" and q["low"] <= o["limit"]:
                book.fill(o, min(q["open"], o["limit"]), t)
            elif o["side"] == "SELL" and q["high"] >= o["limit"]:
                book.fill(o, max(q["open"], o["limit"]), t)
        else:                                           # placed during the session: latest price
            if o["type"] == "MARKET":
                book.fill(o, q["ltp"], t)
            elif o["side"] == "BUY" and q["ltp"] <= o["limit"]:
                book.fill(o, q["ltp"], t)
            elif o["side"] == "SELL" and q["ltp"] >= o["limit"]:
                book.fill(o, q["ltp"], t)
        if o["status"] == "filled" and o["side"] == "SELL" and o["symbol"] not in book.a["positions"]:
            close_out(book, o["symbol"])


def check_stops(book, quotes, day):
    for sym, pos in list(book.a["positions"].items()):
        stop, q = pos.get("stop"), quotes.get(sym)
        if not stop or not q or q.get("date") != day.isoformat():
            continue
        held_from_before = parse(pos["opened"]) < session_open(day)
        hit = q["low"] <= stop if held_from_before else q["ltp"] <= stop
        if hit:
            price = (q["open"] if q["open"] < stop else stop) if held_from_before else q["ltp"]
            o = book.add_order(sym, "SELL", qty=pos["qty"], source="stop", note=f"Stop-loss hit (Rs {stop})")
            book.fill(o, price, now())
            close_out(book, sym)


# ------------------------------------------------------------------------------------------------
# Modes
# ------------------------------------------------------------------------------------------------
def run_eod(init=False):
    ingest_inbox()
    notes = []
    stocks = load_watchlist()
    write_watchlist(stocks)
    tickers, data, errors = fetch(stocks, "1y")
    if errors:
        notes.append(f"No price data for {len(errors)}: " + ", ".join(sorted(errors))[:300])
    BARS.mkdir(parents=True, exist_ok=True)
    for sym, tk in tickers.items():
        if tk in data:
            save(BARS / f"{file_key(sym)}.json", {"symbol": sym, "updated": stamp(), "bars": data[tk]["bars"]})
    syms, idx = build_quotes(tickers, data)
    quotes = write_quotes(syms, idx, market_hours() and traded_today(data))

    analyses = {}
    for s in stocks:
        if s.type == "stock" and s.yahoo in data:
            a = analyse(s.symbol, complete(data[s.yahoo]["bars"]))
            if a:
                analyses[s.symbol] = a
    bench_bars = complete(data[BENCHMARK]["bars"]) if BENCHMARK in data else []
    sig_date = bench_bars[-1][0] if bench_bars else (max(a["date"] for a in analyses.values()) if analyses else None)
    prev = load(DATA / "signals.json", {})
    new_session = init or prev.get("date") != sig_date
    log(f"Signals for {sig_date}: {sum(len(a['buy']) for a in analyses.values())} buy, new session={new_session}")

    bot, mine = Book("bot"), Book("mine")
    trading_days = [b[0] for b in bench_bars]
    # The very first run only sets up data. If it happens while the market is open, the bot waits for
    # the next close instead of buying old signals at a mid-session price.
    first = init or not prev
    if first and market_hours():
        notes.append("First run during market hours: the Signal bot starts trading after today's close.")
    if new_session and sig_date and not (first and market_hours()):
        for book in (bot, mine):
            # day orders that did not fill expire at the close
            close_dt = dt.datetime.combine(dt.date.fromisoformat(sig_date), MARKET_CLOSE, IST)
            for o in book.open_orders():
                if parse(o["created"]) < close_dt:    # its session is over and it did not fill
                    o["status"] = "expired"
                    o["reason"] = "Limit price not reached" if o["type"] == "LIMIT" else "No trade in this stock"
            for sym, pos in book.a["positions"].items():
                opened = parse(pos["opened"]).date().isoformat()
                pos["days"] = sum(1 for d in trading_days if opened < d <= sig_date)
        # bot exits
        for sym, pos in list(bot.a["positions"].items()):
            if any(o["symbol"] == sym and o["side"] == "SELL" for o in bot.open_orders()):
                continue
            a = analyses.get(sym)
            if pos["days"] >= MAX_HOLD_DAYS:
                bot.add_order(sym, "SELL", qty=pos["qty"], source="bot", note=f"Time exit after {pos['days']} sessions")
            elif a and a["exit_hint"] and pos["days"] >= MIN_HOLD_FOR_EMA_EXIT:
                bot.add_order(sym, "SELL", qty=pos["qty"], source="bot", note=a["exit_hint"])
        # bot entries
        pending = [o for o in bot.open_orders() if o["side"] == "BUY"]
        slots = BOT_MAX_POSITIONS - len(bot.a["positions"]) - len(pending)
        free_cash = bot.a["cash"] - sum(o["amount"] or 0 for o in pending) * (1 + COST_PCT)
        cands = sorted(((sym, b) for sym, a in analyses.items() for b in a["buy"]),
                       key=lambda x: (RULE_ORDER[x[1]["rule"]], -(analyses[x[0]]["vol_x"] or 0)))
        taken = set()
        for sym, b in cands:
            if slots <= 0 or free_cash < BOT_TRADE_AMOUNT * (1 + COST_PCT):
                break
            if sym in taken or sym in bot.a["positions"] or any(o["symbol"] == sym for o in bot.open_orders()):
                continue
            a = analyses[sym]
            bot.add_order(sym, "BUY", amount=BOT_TRADE_AMOUNT, source="bot", rule=b["rule"],
                          stop_atr=r2(STOP_ATR_MULT * a["atr"]) if a["atr"] else None,
                          note=f"{b['rule']} signal on {a['date']}")
            taken.add(sym)
            slots -= 1
            free_cash -= BOT_TRADE_AMOUNT * (1 + COST_PCT)

    bench_close = bench_bars[-1][4] if bench_bars else None
    for book in (bot, mine):
        book.mark(quotes)
        if sig_date:
            book.snapshot(sig_date, bench_close)
        book.save()

    # signals.json for the app
    def num(x, nd=2):
        return None if x is None else round(x, nd)

    status = {sym: {"rsi": num(a["rsi"], 1), "ema20": num(a["ema20"]), "ema50": num(a["ema50"]), "ema200": num(a["ema200"]),
                    "macd": num(a["macd"], 3), "signal": num(a["signal"], 3), "atr": num(a["atr"]), "vol_x": num(a["vol_x"]),
                    "high52": a["high52"], "low52": a["low52"], "ret1y": num(a["ret1y"], 4), "close": a["close"],
                    "buy": [b["rule"] for b in a["buy"]], "cautions": a["cautions"], "watch": a["watch"],
                    "exit_hint": a["exit_hint"]} for sym, a in analyses.items()}
    buys = [{"symbol": sym, "rule": b["rule"], "why": b["why"], "close": a["close"], "date": a["date"],
             "stop": r2(a["close"] - STOP_ATR_MULT * a["atr"]) if a["atr"] else None}
            for sym, a in analyses.items() for b in a["buy"]]
    history = prev.get("history", [])
    if new_session:
        history = [h for h in history if h.get("date") != sig_date] + [
            {"date": x["date"], "symbol": x["symbol"], "rule": x["rule"], "close": x["close"]} for x in buys]
    save(DATA / "signals.json", {"date": sig_date, "generated": stamp(), "rules": RULES, "buy": buys,
                                 "watch": [{"symbol": s, "text": w} for s, a in analyses.items() for w in a["watch"]],
                                 "cautions": [{"symbol": s, "text": c} for s, a in analyses.items() for c in a["cautions"]],
                                 "status": status, "history": history[-300:]})
    write_meta("init" if init else "eod", notes)
    log(f"EOD done: {len(analyses)} analysed, bot cash Rs {bot.a['cash']:,.0f}, positions {len(bot.a['positions'])}")


def run_intraday():
    ingest_inbox()
    notes = []
    stocks = load_watchlist()
    tickers, data, errors = fetch(stocks, "5d")
    if errors:
        notes.append(f"No price for {len(errors)}: " + ", ".join(sorted(errors))[:300])
    syms, idx = build_quotes(tickers, data)
    open_today = traded_today(data)
    quotes = write_quotes(syms, idx, market_hours() and open_today, None if open_today else "Market closed today")
    bot, mine = Book("bot"), Book("mine")
    if open_today:
        for book in (bot, mine):
            process_open_orders(book, quotes, today())
            check_stops(book, quotes, today())
    for book in (bot, mine):
        book.save(quotes)
    write_meta("intraday", notes)
    log(f"Intraday done: {len(syms)} prices, traded today={open_today}")


def ingest_inbox() -> int:
    """Turn order files sent by the app into orders on the 'My trades' account."""
    files = sorted(INBOX.glob("*.json"))
    if not files:
        return 0
    stocks = {s.symbol: s for s in load_watchlist()}
    mine = Book("mine")
    placed = 0
    for f in files:
        try:
            req = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            req = {}
        if req.get("action") == "cancel":
            ok = mine.cancel(str(req.get("target", "")))
            log(f"cancel {req.get('target')}: {ok}")
            continue
        oid = re.sub(r"[^A-Za-z0-9]", "", str(req.get("id", "")))[:24] or None
        sym = str(req.get("symbol", "")).upper()
        side = str(req.get("side", "")).upper()
        otype = str(req.get("type", "MARKET")).upper()
        try:
            qty = int(req.get("qty", 0))
            limit = float(req["limit"]) if req.get("limit") not in (None, "") else None
            stop = float(req["stop"]) if req.get("stop") not in (None, "") else None
        except (TypeError, ValueError):
            qty, limit, stop = 0, None, None
        created = None
        try:                                            # when the order was sent from the phone
            sent = parse(str(req.get("sent")))
            if now() - dt.timedelta(minutes=60) <= sent <= now() + dt.timedelta(minutes=2):
                created = stamp(sent)
        except (TypeError, ValueError):
            pass
        o = mine.add_order(sym, side if side in ("BUY", "SELL") else "BUY", qty=max(qty, 0), otype=otype,
                           limit=limit, stop=stop, source="app", oid=oid, created=created)
        if o["status"] != "open" or o.get("fill_price"):
            continue
        s = stocks.get(sym)
        if not s or s.type not in ("stock", "etf"):
            mine.reject(o, "Not a tradable symbol in your watchlist")
        elif side not in ("BUY", "SELL") or qty < 1:
            mine.reject(o, "Invalid side or quantity")
        elif otype not in ("MARKET", "LIMIT") or (otype == "LIMIT" and not limit):
            mine.reject(o, "Invalid order type or limit price")
        elif stop is not None and side == "BUY" and limit and stop >= limit:
            mine.reject(o, "Stop-loss must be below the buy price")
        else:
            placed += 1
    mine.save(load(DATA / "quotes.json", {}).get("symbols", {}))
    for f in files:                                     # only now that the orders are safely recorded
        f.unlink(missing_ok=True)
    log(f"Inbox: {len(files)} file(s), {placed} new order(s)")
    return placed


def run_orders():
    ingest_inbox()
    if market_hours():
        run_intraday()          # fills market orders at the latest price, checks stops for everyone
    else:
        write_meta("orders", ["Market closed: new orders are after-market orders and fill at the next open."])


def needs_eod() -> bool:
    """True if the end-of-day job has not run since the most recent weekday close."""
    runs = load(DATA / "meta.json", {}).get("runs", {})
    done = [parse(runs[k]) for k in ("eod", "init") if runs.get(k)]
    t = now()
    due = dt.datetime.combine(t.date(), BARS_FINAL_AFTER, IST)
    while due > t or due.weekday() >= 5:
        due -= dt.timedelta(days=1)
    return not done or max(done) < due


def run_morning():
    from .news import build_news
    out = build_news()
    write_meta("morning", list(nf.NOTES)[-5:])
    log(f"Morning news done: {out.name}")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", required=True, choices=["init", "morning", "intraday", "eod", "orders"])
    a = ap.parse_args(argv)
    ACCOUNTS.mkdir(parents=True, exist_ok=True)
    INBOX.mkdir(parents=True, exist_ok=True)
    try:
        if a.mode == "init":
            run_eod(init=True)
            return
        ingest_inbox()                                  # orders from the app are recorded first, in every mode
        if a.mode != "eod" and needs_eod():             # a missed or late end-of-day run is caught up first
            log("Catching up the end-of-day run")
            run_eod()
        {"eod": run_eod, "intraday": run_intraday, "orders": run_orders, "morning": run_morning}[a.mode]()
    except Exception:                                   # keep a record for the app, then fail the job
        write_meta(a.mode, ["FAILED: " + traceback.format_exc()[-600:]])
        raise


if __name__ == "__main__":
    sys.exit(main())
