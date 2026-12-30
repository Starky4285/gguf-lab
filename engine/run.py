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
import time
import traceback

from . import news_finder as nf
from . import calls as outside
from . import correct
from . import friday as fri
from . import karen as karen_bot
from . import daily
from . import newscheck
from . import review
from . import study
from . import universe
from . import veronica as ver_bot
from . import mark7 as mk7_bot
from . import vision as vis_bot
from .config import (MARKET_FILTER_EMA, ACCOUNTS, BARS, BARS_FINAL_AFTER, BENCHMARK, BOT_MAX_POSITIONS, BOT_STRENGTH_DAYS, BOT_TRADE_AMOUNT,
                     COST_PCT, EVERY_TRADE_AMOUNT, DATA, HISTORY_RANGE, INBOX, INDICES, IST, KAREN_HOLD_DAYS, MARKET_CLOSE, MARKET_OPEN, MAX_HOLD_DAYS, MIN_HOLD_FOR_EMA_EXIT,
                     NEWS_CHECK, STOP_ATR_MULT, WATCHLIST_CSV)
from .paper import Book, due_at_open
from .prices import many
from .signals import RULES, analyse
from .indicators import ema
from .util import load, market_hours, now, parse, r2, save, session_open, stamp, today

RULE_ORDER = {"R1": 0, "R2": 1, "R3": 2}
BOTS = ("bot", "every")                   # accounts that trade the signals by themselves
NEWS_BOTS = BOTS + ("karen",)             # accounts whose buys and holdings get the daily red-flag news check
ALL_BOOKS = ("bot", "mine", "every", "vision", "karen", "veronica", "mark7")
NEWSCHECK_FILE = DATA / "newscheck.json"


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


def all_stocks():
    """The watchlist plus the wider list the bots scan (engine/universe.py)."""
    watch = load_watchlist()
    stocks = watch + universe.extra_stocks(watch)
    known = {s.symbol for s in stocks}
    names = ver_bot.names()                             # Veronica trades liquid NSE stocks outside these lists too
    for sym in sorted(active_symbols() - known):        # held by Veronica, or still held after it left the wider list
        stocks.append(extra_stock(sym, names))
    return stocks


def extra_stock(sym, names):
    """A stock that is on neither list but that a bot is in."""
    if sym in names:
        return nf.Stock(sym, "NSE", [universe.TAG], "stock", f'"{universe.short_name(names[sym])}"', sym + ".NS", "Veronica's list of liquid NSE stocks")
    return nf.Stock(sym, "NSE", [universe.TAG], "stock", "", sym + ".NS", "No longer in the NIFTY 500")


def may_buy(own, a, b) -> bool:
    """Is this signal allowed by the rule changes a bot made itself (engine/correct.py)?"""
    return correct.allowed(own, b["rule"], a["rsi"], 100 * (a["close"] / a["ema20"] - 1) if a["ema20"] else None)


def strength(bars) -> float:
    """A stock's return over the last BOT_STRENGTH_DAYS sessions. Jarvis buys the strongest signals first; a stock
    with too little history goes last."""
    if not bars or len(bars) <= BOT_STRENGTH_DAYS or bars[-1 - BOT_STRENGTH_DAYS][4] <= 0:
        return -1.0
    return bars[-1][4] / bars[-1 - BOT_STRENGTH_DAYS][4] - 1


def active_symbols() -> set:
    """Stocks some bot holds, has an order in, or plans to trade: their prices and candles are kept
    up to date even when they are not on the watchlist."""
    out = set()
    for key in ("bot", "mine", "every", "friday", "vision", "karen", "veronica", "mark7"):
        a = load(ACCOUNTS / f"{key}.json", {})
        out |= set(a.get("positions") or {})
        out |= {o["symbol"] for o in a.get("orders") or [] if o.get("status") == "open"}
        if (a.get("plan") or {}).get("symbol"):
            out.add(a["plan"]["symbol"])
    return out


def shown(stocks, extra_syms=()):
    """Watchlist stocks, and those from the wider list that the bots are in (or that gave a signal)."""
    keep = active_symbols() | set(extra_syms)
    return [s for s in stocks if not universe.is_extra(s) or s.symbol in keep]


def write_watchlist(stocks):
    save(DATA / "watchlist.json", {"updated": stamp(), "stocks": [
        {"symbol": s.symbol, "name": display_name(s), "exchange": s.exchange, "lists": s.lists,
         "type": s.type, "yahoo": s.yahoo, "note": s.note, "file": file_key(s.symbol),
         **({"universe": True} if universe.is_extra(s) else {})} for s in stocks]})


def bars_file(sym: str, ticker: str):
    """Saved daily candles: one file per stock, plus one per index (file name starts with 'index-')."""
    if ticker in INDICES.values():
        name = next(n for n, t in INDICES.items() if t == ticker)
        return BARS / f"index-{file_key(name)}.json"
    return BARS / f"{file_key(sym)}.json"


def merge_saved(tickers, data):
    """Yahoo's short ranges sometimes leave out the last finished session (on 16 Dec the 05:45 run got
    14 Dec as the latest day). Fill such gaps from the candles saved by the end-of-day run, so a quote
    never goes back to an older day, and a day once saved is kept (Yahoo's NIFTY series lost 15 Dec
    by 16 Dec evening). Fresh candles win for any date both have."""
    pairs = list(tickers.items()) + [(n, t) for n, t in INDICES.items()]
    for sym, tk in pairs:
        if tk not in data:
            continue
        saved = load(bars_file(sym, tk), {}).get("bars") or []
        if not saved:
            continue
        by_day = {b[0]: b for b in saved}
        by_day.update({b[0]: b for b in data[tk]["bars"]})
        data[tk]["bars"] = [by_day[d] for d in sorted(by_day)]


def fetch(stocks, rng):
    tickers = {s.symbol: s.yahoo for s in stocks}
    data, errors = many(list(tickers.values()) + list(INDICES.values()), rng)
    merge_saved(tickers, data)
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


def quotes_at(tickers, data, day_iso):
    """Quotes built from each stock's candle for one session date (used to settle a whole day at once)."""
    out = {}
    for sym, tk in tickers.items():
        bars = (data.get(tk) or {}).get("bars") or []
        for i in range(len(bars) - 1, -1, -1):
            if bars[i][0] == day_iso:
                out[sym] = quote_of(bars[:i + 1])
                break
            if bars[i][0] < day_iso:
                break
    return out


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
    meta = load(DATA / "meta.json", {})
    meta.setdefault("runs", {})[mode] = stamp()
    meta["updated"] = stamp()
    meta["version"] = int(now().timestamp())
    meta["last_mode"] = mode
    meta["notes"] = notes[-10:]
    meta["settings"] = {"start_capital": 100000, "bot_trade_amount": BOT_TRADE_AMOUNT,
                        "bot_max_positions": BOT_MAX_POSITIONS, "every_trade_amount": EVERY_TRADE_AMOUNT,
                        "cost_pct": COST_PCT,
                        "stop_atr_mult": STOP_ATR_MULT, "max_hold_days": MAX_HOLD_DAYS, "news_check": NEWS_CHECK}
    save(DATA / "meta.json", meta)


# ------------------------------------------------------------------------------------------------
# Order handling shared by intraday and orders modes
# ------------------------------------------------------------------------------------------------
def close_out(book, sym):
    for o in book.open_orders():
        if o["symbol"] == sym and o["side"] == "SELL":
            book.cancel(o["id"], "Position already closed")


def session_close(day):
    return dt.datetime.combine(day, MARKET_CLOSE, IST)


def process_open_orders(book, quotes, day):
    t = now()
    for o in book.open_orders():
        q = quotes.get(o["symbol"])
        if not q or q.get("date") != day.isoformat():
            continue                                    # no trade in this stock today (yet)
        if parse(o["created"]) > session_close(day):
            continue                                    # placed after this session ended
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
        if not stop or not q or q.get("date") != day.isoformat() or parse(pos["opened"]) > session_close(day):
            continue
        # Held since the open (bought earlier, or filled at today's open): the day's low shows whether the
        # stop was touched between runs, so a late run still sells at the stop and not at a later price.
        held_from_before = parse(pos["opened"]) <= session_open(day)
        hit = q["low"] <= stop if held_from_before else q["ltp"] <= stop
        if hit:
            price = (q["open"] if q["open"] < stop else stop) if held_from_before else q["ltp"]
            o = book.add_order(sym, "SELL", qty=pos["qty"], source="stop", note=f"Stop-loss hit (Rs {stop})")
            book.fill(o, price, now())
            close_out(book, sym)


def record_news(entries):
    if not entries:
        return
    old = load(NEWSCHECK_FILE, {}).get("entries", [])
    stamped = [{**e, "checked": stamp()} for e in entries]
    save(NEWSCHECK_FILE, {"updated": stamp(), "entries": (stamped + old)[:300]})


_NEWS_CACHE = {}


def news_flags(stock):
    """Red flags for one stock, looked up once per run (both bots ask about the same signals)."""
    if stock.symbol not in _NEWS_CACHE:
        _NEWS_CACHE[stock.symbol] = newscheck.check(stock)
        time.sleep(nf.GOOGLE_DELAY_SECONDS)
    return _NEWS_CACHE[stock.symbol]


def ensure_news_check():
    """Once a day, before the bot's planned buys fill: cancel buys and sell holdings on red-flag news.
    A buy due at today's open can only be cancelled by news published before the open (no hindsight)."""
    t = now()
    if not NEWS_CHECK or t.weekday() >= 5:
        return
    meta = load(DATA / "meta.json", {})
    if (meta.get("news_check") or {}).get("date") == t.date().isoformat():
        return
    stocks = {s.symbol: s for s in all_stocks()}
    opening = session_open(t.date())
    entries, failed, checked = [], [], set()
    quotes = load(DATA / "quotes.json", {}).get("symbols", {})
    for key in NEWS_BOTS:
        bot = Book(key)
        who = bot.a["name"] + ": "
        buys = [o for o in bot.open_orders() if o["side"] == "BUY"]
        syms = sorted({o["symbol"] for o in buys} | set(bot.a["positions"]))
        for sym in syms:
            st = stocks.get(sym)
            if not st or st.type != "stock":
                continue
            checked.add(sym)
            flags = news_flags(st)
            if flags is None:
                if sym not in failed:
                    failed.append(sym)
                continue
            for o in [o for o in buys if o["symbol"] == sym and o["status"] == "open"]:
                cutoff = min(t, opening) if parse(o["created"]) < opening else t
                hits = [f for f in flags if parse(f["time"]) <= cutoff]
                if hits:
                    f = hits[0]
                    bot.cancel(o["id"], f"News check: {f['flag']}: {f['title']}")
                    entries.append({**f, "action": who + "Planned buy cancelled", "account": key})
            pos = bot.a["positions"].get(sym)
            if pos and not any(o["symbol"] == sym and o["side"] == "SELL" for o in bot.open_orders()):
                hits = [f for f in flags if f["serious"] and parse(f["time"]) > parse(pos["opened"])]
                if hits:
                    f = hits[0]
                    # News from before today's open, seen only after the open (a late run): the sale still
                    # happens at today's open, as it would have if the check had run on time.
                    early = t > opening and parse(f["time"]) <= opening and parse(pos["opened"]) < opening
                    created = stamp(opening - dt.timedelta(minutes=1)) if early else None
                    bot.add_order(sym, "SELL", qty=pos["qty"], source="bot", created=created,
                                  note=f"News check: {f['flag']}: {f['title']}")
                    entries.append({**f, "action": who + "Holding sold", "account": key})
        bot.save(quotes)
    syms = checked
    record_news(entries)
    meta = load(DATA / "meta.json", {})
    meta["news_check"] = {"date": t.date().isoformat(), "time": stamp(), "checked": len(syms),
                          "flags": len(entries), "failed": failed}
    save(DATA / "meta.json", meta)
    log(f"News check: {len(syms)} checked, {len(entries)} action(s), {len(failed)} failed")


# ------------------------------------------------------------------------------------------------
# Modes
# ------------------------------------------------------------------------------------------------
def run_eod(init=False):
    ingest_inbox()
    ensure_news_check()
    notes = []
    uni = universe.refresh()
    stocks = all_stocks()
    stock_by = {s.symbol: s for s in stocks}
    tickers, data, errors = fetch(stocks, HISTORY_RANGE)
    if errors:
        notes.append(f"No price data for {len(errors)}: " + ", ".join(sorted(errors))[:300])

    # Signals: every watchlist stock, and every stock of the wider list that is liquid enough today
    analyses, scanned = {}, 0
    held_before = active_symbols()
    for s in stocks:
        if s.type == "stock" and s.yahoo in data:
            bars = complete(data[s.yahoo]["bars"])
            if universe.is_extra(s) and s.symbol not in held_before and not universe.qualified(bars):
                continue
            scanned += 1
            a = analyse(s.symbol, bars)
            if a:
                analyses[s.symbol] = a
    # Kept for the app: the watchlist, plus wider-list stocks a bot is in or that gave a signal today.
    # (Saving 500 more candle files every day would only bloat the repository.)
    signalled = {sym for sym, a in analyses.items() if a["buy"]}
    visible = [s for s in stocks if not universe.is_extra(s) or s.symbol in held_before or s.symbol in signalled]
    vis = {s.symbol for s in visible}
    write_watchlist(visible)
    BARS.mkdir(parents=True, exist_ok=True)
    for sym, tk in list(tickers.items()) + list(INDICES.items()):
        if tk in data and (sym in vis or tk in INDICES.values()):
            save(bars_file(sym, tk), {"symbol": sym, "updated": stamp(), "bars": data[tk]["bars"]})
    syms, idx = build_quotes({k: v for k, v in tickers.items() if k in vis}, data)
    quotes = write_quotes(syms, idx, market_hours() and traded_today(data))
    bench_bars = complete(data[BENCHMARK]["bars"]) if BENCHMARK in data else []
    sig_date = bench_bars[-1][0] if bench_bars else (max(a["date"] for a in analyses.values()) if analyses else None)
    prev = load(DATA / "signals.json", {})
    # Only a newer session counts: if Yahoo leaves out the last day, the bot must not trade old signals again.
    new_session = init or (bool(sig_date) and (not prev.get("date") or sig_date > prev["date"]))
    blocked, news_entries, news_failed = {}, [], []
    log(f"Signals for {sig_date}: {sum(len(a['buy']) for a in analyses.values())} buy, new session={new_session}")

    bot, mine, every, vision, karen, veronica, mark7 = (Book(k) for k in ALL_BOOKS)
    books = (bot, mine, every, vision, karen, veronica, mark7)
    # Market filter: no new buys for Jarvis and Ultron while NIFTY is below its 50-day EMA
    market_ok, market_note = True, None
    if MARKET_FILTER_EMA and len(bench_bars) > MARKET_FILTER_EMA:
        level = ema([b[4] for b in bench_bars], MARKET_FILTER_EMA)[-1]
        market_ok = bench_bars[-1][4] > level
        market_note = (f"NIFTY closed at {bench_bars[-1][4]:,.0f}, {'above' if market_ok else 'below'} its "
                       f"{MARKET_FILTER_EMA}-day EMA ({level:,.0f}): " + ("new buys allowed." if market_ok else "Jarvis and Ultron place no new buys."))
        if not market_ok:
            notes.append(market_note)
    trading_days = [b[0] for b in bench_bars]
    if sig_date:                                        # settle the session from its candles, in case the
        q_sd = quotes_at(tickers, data, sig_date)       # 30-minute runs missed anything (fills, stop-losses)
        sd = dt.date.fromisoformat(sig_date)
        for book in books:
            process_open_orders(book, q_sd, sd)
            check_stops(book, q_sd, sd)
    bars_now = {sym: complete(data[tk]["bars"]) for sym, tk in tickers.items() if tk in data}
    watch_syms = {s.symbol for s in stocks if not universe.is_extra(s)}

    def self_correct(which, prices):
        """Losing bots change something by themselves (engine/correct.py), before today's orders are made."""
        try:
            for b in which:
                b.mark(prices)
            days = [d for d in trading_days if d <= sig_date]
            for e in correct.run(which, days, bars_now, watch_syms, bench_bars):
                notes.append(e["text"])
                log("Self-correction: " + e["text"])
        except Exception as e:                          # noqa: BLE001 - never stop the bots
            notes.append(f"Self-correction failed: {str(e)[:150]}")

    # The very first run only sets up data. If it happens while the market is open, the bot waits for
    # the next close instead of buying old signals at a mid-session price.
    first = init or not prev
    if first and market_hours():
        notes.append("First run during market hours: the bots start trading after today's close.")
    if new_session and sig_date and not (first and market_hours()):
        for book in books:
            # day orders that did not fill expire at the close
            close_dt = dt.datetime.combine(dt.date.fromisoformat(sig_date), MARKET_CLOSE, IST)
            for o in book.open_orders():
                if parse(o["created"]) < close_dt:    # its session is over and it did not fill
                    o["status"] = "expired"
                    o["reason"] = "Limit price not reached" if o["type"] == "LIMIT" else "No trade in this stock"
            for sym, pos in book.a["positions"].items():
                opened = parse(pos["opened"]).date().isoformat()
                pos["days"] = sum(1 for d in trading_days if opened < d <= sig_date)
        self_correct((bot, every, karen), quotes)
        # exits: the same rules for both bots
        for book in (bot, every):
            for sym, pos in list(book.a["positions"].items()):
                if any(o["symbol"] == sym and o["side"] == "SELL" for o in book.open_orders()):
                    continue
                a = analyses.get(sym)
                if pos["days"] >= MAX_HOLD_DAYS:
                    book.add_order(sym, "SELL", qty=pos["qty"], source="bot", note=f"Time exit after {pos['days']} sessions")
                elif a and a["exit_hint"] and pos["days"] >= MIN_HOLD_FOR_EMA_EXIT:
                    book.add_order(sym, "SELL", qty=pos["qty"], source="bot", note=a["exit_hint"])
        # Karen: a fixed holding period (her buys are decided in the morning run)
        for sym, pos in karen.a["positions"].items():
            if pos["days"] >= KAREN_HOLD_DAYS and not any(o["symbol"] == sym and o["side"] == "SELL" for o in karen.open_orders()):
                karen.add_order(sym, "SELL", qty=pos["qty"], source="bot", note=f"Time exit after {pos['days']} sessions")
        # bot entries
        own = correct.live("bot")                       # rule changes the bot made itself
        pending = [o for o in bot.open_orders() if o["side"] == "BUY"]
        # A holding with a sale queued leaves at the same open the new buys fill at (sales are older
        # orders, so they fill first): its slot is free, and most of its value counts as cash.
        leaving = {o["symbol"] for o in bot.open_orders() if o["side"] == "SELL" and o["symbol"] in bot.a["positions"]
                   and (o["qty"] or 0) >= bot.a["positions"][o["symbol"]]["qty"]}
        slots = BOT_MAX_POSITIONS - len(bot.a["positions"]) + len(leaving) - len(pending)
        free_cash = bot.a["cash"] - sum(o["amount"] or 0 for o in pending) * (1 + COST_PCT)
        for sym in leaving:
            a = analyses.get(sym)
            if a:
                free_cash += 0.95 * a["close"] * bot.a["positions"][sym]["qty"]
        # Strongest first: by 6-month return (R1 is left out through `own`, see BOT_SKIP_RULES).
        cands = sorted(((sym, b) for sym, a in analyses.items() for b in a["buy"] if may_buy(own, a, b)),
                       key=lambda x: (-strength(bars_now.get(x[0])), RULE_ORDER[x[1]["rule"]])) if market_ok else []
        taken, pricey = set(), []
        for sym, b in cands:
            if slots <= 0 or free_cash < BOT_TRADE_AMOUNT * (1 + COST_PCT):
                break
            if sym in taken or sym in blocked or sym in bot.a["positions"] or any(o["symbol"] == sym for o in bot.open_orders()):
                continue
            if analyses[sym]["close"] * (1 + COST_PCT) > BOT_TRADE_AMOUNT:
                if sym not in pricey:                   # one share costs more than a whole buy: the slot goes to the next signal
                    pricey.append(sym)
                continue
            if NEWS_CHECK and stock_by.get(sym):
                flags = news_flags(stock_by[sym])
                if flags is None:
                    news_failed.append(sym)
                elif flags:
                    blocked[sym] = flags[0]
                    news_entries.append({**flags[0], "action": "Buy skipped"})
                    continue
            a = analyses[sym]
            bot.add_order(sym, "BUY", amount=BOT_TRADE_AMOUNT, source="bot", rule=b["rule"],
                          stop_atr=r2(own["stop_atr"] * a["atr"]) if a["atr"] else None,
                          note=f"{b['rule']} signal on {a['date']}; 6-month return {100 * strength(bars_now.get(sym)):+.0f}%")
            taken.add(sym)
            slots -= 1
            free_cash -= BOT_TRADE_AMOUNT * (1 + COST_PCT)

        if pricey:
            notes.append(f"Jarvis skipped {', '.join(pricey)}: one share costs more than Rs {BOT_TRADE_AMOUNT:,.0f}.")

    # Ultron (every-signal bot): buys every signal (same news check), no limit on stocks or money. It keeps its
    # own record of which session's signals it has acted on, so it starts with the latest signals.
    if sig_date and sig_date > (every.a.get("signals_done") or "") and not (first and market_hours()):
        own = correct.live("every")
        cands = sorted(((sym, b) for sym, a in analyses.items() for b in a["buy"] if may_buy(own, a, b)),
                       key=lambda x: (RULE_ORDER[x[1]["rule"]], -(analyses[x[0]]["vol_x"] or 0))) if market_ok else []
        placed = 0
        for sym, b in cands:
            if sym in blocked or sym in every.a["positions"] or any(o["symbol"] == sym for o in every.open_orders()):
                continue
            if NEWS_CHECK and stock_by.get(sym):
                flags = news_flags(stock_by[sym])
                if flags is None:
                    if sym not in news_failed:
                        news_failed.append(sym)
                elif flags:
                    blocked[sym] = flags[0]
                    news_entries.append({**flags[0], "action": "Buy skipped"})
                    continue
            a = analyses[sym]
            every.add_order(sym, "BUY", amount=EVERY_TRADE_AMOUNT, source="bot", rule=b["rule"],
                            stop_atr=r2(own["stop_atr"] * a["atr"]) if a["atr"] else None,
                            note=f"{b['rule']} signal on {a['date']}")
            placed += 1
        every.a["signals_done"] = sig_date
        log(f"Ultron: {placed} buy order(s) for the next open")

    # Vision: once a month, rotate into the strongest stocks
    if sig_date and not (first and market_hours()):
        try:
            vis_bot.rebalance(vision, sig_date, {sym: complete(data[tk]["bars"]) for sym, tk in tickers.items() if tk in data},
                              analyses, bench_bars, log)
        except Exception as e:                          # noqa: BLE001 - never stop the other bots
            notes.append(f"Vision could not rebalance: {str(e)[:150]}")

    # Veronica: a model scores every liquid NSE stock; the 5 best are bought at the next open and held 5 sessions
    ver_bars = {}
    if sig_date and not (first and market_hours()):
        try:
            def more(syms):
                tk = {s: s + ".NS" for s in syms}
                got, _ = many(list(tk.values()), HISTORY_RANGE, workers=8)
                ver_bars.update({s: complete(got[t]["bars"]) for s, t in tk.items() if t in got})
                return ver_bars
            for sym, pos in veronica.a["positions"].items():        # also when this is not a new session for the other bots
                opened = parse(pos["opened"]).date().isoformat()
                pos["days"] = sum(1 for d in trading_days if opened < d <= sig_date)
            did = ver_bot.run(veronica, sig_date, {s: b for s, b in bars_now.items() if tickers[s] == s + ".NS"}, bench_bars, more, log, notes)
            names = ver_bot.names()
            for sym, b in (did.get("bars") or {}).items():          # new picks from outside the lists: the app needs their prices and candles
                if sym not in stock_by:
                    s = extra_stock(sym, names)
                    stocks.append(s)
                    stock_by[sym], tickers[sym], data[s.yahoo] = s, s.yahoo, {"bars": b}
        except Exception as e:                          # noqa: BLE001 - never stop the other bots
            notes.append(f"Veronica could not trade: {str(e)[:200]}")
            log("Veronica failed: " + traceback.format_exc()[-800:])

    # Mark 7: at the first close of each month it ranks the same liquid NSE stocks and sizes its holdings by volatility
    if sig_date and not (first and market_hours()):
        try:
            def rest(syms):
                got, _ = many([s + ".NS" for s in syms], HISTORY_RANGE, workers=8) if syms else ({}, None)
                return {s: complete(got[s + ".NS"]["bars"]) for s in syms if s + ".NS" in got}
            names = ver_bot.names()
            new = mk7_bot.run(mark7, sig_date, names, {**ver_bars, **{s: b for s, b in bars_now.items() if tickers[s] == s + ".NS"}}, bench_bars, rest, log)
            for sym, b in new.items():
                if sym not in stock_by:
                    s = extra_stock(sym, names)
                    stocks.append(s)
                    stock_by[sym], tickers[sym], data[s.yahoo] = s, s.yahoo, {"bars": b}
        except Exception as e:                          # noqa: BLE001 - never stop the other bots
            notes.append(f"Mark 7 could not rank: {str(e)[:200]}")
            log("Mark 7 failed: " + traceback.format_exc()[-800:])

    # Friday: finish the session from its 1-minute candles (in case the watcher stopped), then pick tomorrow's stock
    friday = Book("friday")
    if sig_date and not (first and market_hours()):
        try:
            fri.step(friday, final=True)
        except Exception as e:                          # noqa: BLE001 - Yahoo hiccup: the next run tries again
            notes.append(f"Friday could not check today's 1-minute prices: {str(e)[:150]}")
        if not friday.a["positions"]:
            for o in friday.open_orders():
                if (o.get("plan_day") or "") > sig_date:
                    continue                            # a plan for a later day (the market was closed)
                friday.cancel(o["id"], "Not traded that day")
                if friday.a.get("plan") and friday.a["plan"].get("order") == o["id"]:
                    friday.a["plan"]["status"] = "skipped"
            if new_session:
                self_correct((friday,), {})
            fri.plan_next(friday, sig_date, analyses, data, tickers, stock_by, news_flags, quotes)
    books = (bot, mine, every, vision, karen, veronica, mark7, friday)

    bench_close = bench_bars[-1][4] if bench_bars else None
    # The equity row for sig_date is only written while the latest prices still belong to that session.
    # A late run during the next session (on 15 Dec one ran at 13:29) would otherwise overwrite the
    # 14 Dec row with 15 Dec prices and the 15 Dec buys.
    live_day = data[BENCHMARK]["bars"][-1][0] if BENCHMARK in data else sig_date
    for book in books:
        book.mark(quotes)
        started = not book.a.get("unlimited") or (book.a.get("capital_used") or 0) > 0
        if sig_date and live_day <= sig_date and started:
            book.snapshot(sig_date, bench_close)
        book.save()
    # Stocks from the wider list that a bot only picked in this run (Vision's monthly choice): show them too
    late = [s for s in stocks if universe.is_extra(s) and s.symbol not in vis and s.symbol in active_symbols()]
    if late:
        write_watchlist(visible + late)
        for s in late:
            if s.yahoo in data:
                save(bars_file(s.symbol, s.yahoo), {"symbol": s.symbol, "updated": stamp(), "bars": data[s.yahoo]["bars"]})
        more, _ = build_quotes({s.symbol: s.yahoo for s in late}, data)
        quotes = write_quotes(more, idx, market_hours() and traded_today(data))
    if sig_date and live_day <= sig_date:
        try:
            daily.build(books, sig_date, bench_bars, None if market_ok else market_note)    # the day's assessment of every bot, for the app
        except Exception as e:                          # noqa: BLE001 - a report must never stop the engine
            notes.append(f"Daily report failed: {str(e)[:150]}")
        try:                                            # post-mortems and the day/week/month review
            review.build(books, sig_date, {**ver_bars, **{sym: complete(data[tk]["bars"]) for sym, tk in tickers.items() if tk in data}}, bench_bars)
        except Exception as e:                          # noqa: BLE001
            notes.append(f"Review failed: {str(e)[:150]}")

    # signals.json for the app
    def num(x, nd=2):
        return None if x is None else round(x, nd)

    status = {sym: {"rsi": num(a["rsi"], 1), "ema20": num(a["ema20"]), "ema50": num(a["ema50"]), "ema200": num(a["ema200"]),
                    "macd": num(a["macd"], 3), "signal": num(a["signal"], 3), "atr": num(a["atr"]), "vol_x": num(a["vol_x"]),
                    "high52": a["high52"], "low52": a["low52"], "ret1y": num(a["ret1y"], 4), "close": a["close"],
                    "buy": [b["rule"] for b in a["buy"]], "cautions": a["cautions"], "watch": a["watch"],
                    "exit_hint": a["exit_hint"]} for sym, a in analyses.items() if sym in vis}
    old_news = {x["symbol"]: x.get("news") for x in prev.get("buy", []) if x.get("news")} if not new_session else {}
    buys = [{"symbol": sym, "rule": b["rule"], "why": b["why"], "close": a["close"], "date": a["date"],
             "stop": r2(a["close"] - STOP_ATR_MULT * a["atr"]) if a["atr"] else None,
             "news": blocked.get(sym) or old_news.get(sym)}
            for sym, a in analyses.items() for b in a["buy"]]
    record_news(news_entries)
    if news_failed:
        notes.append("News check could not reach Google News for: " + ", ".join(news_failed))
    history = prev.get("history", [])
    if new_session:
        history = [h for h in history if h.get("date") != sig_date] + [
            {"date": x["date"], "symbol": x["symbol"], "rule": x["rule"], "close": x["close"],
             **({"news_block": f"{x['news']['flag']}: {x['news']['title']}"} if x.get("news") else {})} for x in buys]
    save(DATA / "signals.json", {"date": sig_date, "generated": stamp(), "rules": RULES, "buy": buys,
                                 "watch": [{"symbol": s, "text": w} for s, a in analyses.items() if s in vis for w in a["watch"]],
                                 "cautions": [{"symbol": s, "text": c} for s, a in analyses.items() if s in vis for c in a["cautions"]],
                                 "status": status, "history": history[-300:],
                                 "scanned": {"stocks": scanned, "watchlist": sum(1 for s in stocks if not universe.is_extra(s) and s.type == "stock"),
                                             "wider_list": len(uni.get("stocks") or []), "source": uni.get("source")},
                                 "market": {"ok": market_ok, "note": market_note}})
    collect_calls(stocks, notes)
    if sig_date and live_day <= sig_date:
        try:                                            # last: headlines take a minute, and nothing depends on it
            build_study(log, books, sig_date, stocks, {sym: complete(data[tk]["bars"]) for sym, tk in tickers.items() if tk in data}, bench_bars, analyses)
        except Exception as e:                          # noqa: BLE001
            notes.append(f"Self-study failed: {str(e)[:150]}")
    write_meta("init" if init else "eod", notes)
    log(f"EOD done: {len(analyses)} analysed, Jarvis cash Rs {bot.a['cash']:,.0f}, positions {len(bot.a['positions'])}; "
        f"Ultron positions {len(every.a['positions'])}; Veronica positions {len(veronica.a['positions'])}; Mark 7 positions {len(mark7.a['positions'])}; Friday value Rs {friday.a.get('value', friday.a['cash']):,.0f}, "
        f"plan {(friday.a.get('plan') or {}).get('symbol') or 'none'}")


def build_study(log, books=None, day=None, stocks=None, bars=None, bench=None, analyses=None):
    """The self-study part of the review (engine/study.py). Without arguments it reads fresh prices itself
    and writes only study.json, which is how a preview is made."""
    if books is None:
        stocks = all_stocks()
        tickers, data, _ = fetch(stocks, HISTORY_RANGE)
        bars = {sym: complete(data[tk]["bars"]) for sym, tk in tickers.items() if tk in data}
        bench = complete(data[BENCHMARK]["bars"])
        day = bench[-1][0]
        analyses = {sym: a for sym, b in bars.items() if universe.qualified(b) for a in [analyse(sym, b)] if a}
        books = [Book(k) for k in review.BOTS]
    accounts = {b.key: b.a for b in books if b.key in review.BOTS}
    ranks = {sym: k + 1 for k, (_, sym) in enumerate(vis_bot.rank(bars, analyses))}
    out = study.build(accounts, day, stocks, bars, bench, load(DATA / "calls.json", {}).get("calls") or [],
                      load(DATA / "signals.json", {}).get("history") or [], ranks)
    log(f"Self-study for {day}: {out['stocks']} stocks, {len(out['weeks'])} week(s)")


def run_intraday():
    ingest_inbox()
    ensure_news_check()
    notes = []
    stocks = shown(all_stocks())                        # the watchlist and whatever else the bots are in
    tickers, data, errors = fetch(stocks, "5d")
    if errors:
        notes.append(f"No price for {len(errors)}: " + ", ".join(sorted(errors))[:300])
    syms, idx = build_quotes(tickers, data)
    open_today = traded_today(data)
    quotes = write_quotes(syms, idx, market_hours() and open_today, None if open_today else "Market closed today")
    books = [Book(k) for k in ALL_BOOKS]
    if open_today:
        for book in books:
            process_open_orders(book, quotes, today())
            check_stops(book, quotes, today())
    for book in books:
        book.save(quotes)
    # Friday is watched every minute by its own run. If that has not reported for a while, catch up here.
    friday = Book("friday")
    beat = friday.a.get("heartbeat")
    if open_today and market_hours() and (not beat or (now() - parse(beat)).total_seconds() > 12 * 60):
        try:
            if fri.step(friday):
                notes.append("Friday was brought up to date by this run (its minute-by-minute watcher was not reporting).")
            fri.save_book(friday)
        except Exception as e:                          # noqa: BLE001
            notes.append(f"Friday catch-up failed: {str(e)[:150]}")
    write_meta("intraday", notes)
    log(f"Intraday done: {len(syms)} prices, traded today={open_today}")


def ingest_inbox() -> int:
    """Turn order files sent by the app into orders on the 'My trades' account."""
    files = sorted(INBOX.glob("*.json"))
    if not files:
        return 0
    stocks = {s.symbol: s for s in all_stocks()}
    mine = Book("mine")
    placed = 0
    for f in files:
        try:
            req = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            req = {}
        action = req.get("action", "place")
        if action == "cancel":
            ok = mine.cancel(str(req.get("target", "")))
            log(f"cancel {req.get('target')}: {ok}")
            continue
        if action != "place":
            continue                                    # e.g. "refresh": the app only wanted a fresh run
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


def collect_calls(stocks, notes):
    """Refresh calls.json. Returns the calls, or None if that failed (nothing else depends on them)."""
    try:
        calls, feeds = outside.collect(stocks, log)
        bad = [f["label"] for f in feeds.values() if not f["ok"]]
        if bad:
            notes.append("Karen could not read: " + ", ".join(bad))
        return calls
    except Exception as e:                              # noqa: BLE001
        notes.append(f"Outside calls failed: {str(e)[:150]}")
        return None


def run_karen(notes):
    """Before the open: read the evening's filings, deals and broker calls, then place Karen's orders."""
    stocks = all_stocks()
    calls = collect_calls(stocks, notes)
    if calls is None:
        return
    karen = Book("karen")
    by = {s.symbol: s for s in stocks}

    def bars_of(syms):
        tickers = {s: by[s].yahoo for s in syms if s in by}
        data, _ = many(list(tickers.values()), "6mo")
        merge_saved(tickers, data)
        return {s: complete(data[t]["bars"]) for s, t in tickers.items() if t in data}
    try:
        bought, bars = karen_bot.decide(karen, calls, by, bars_of, news_flags, load(DATA / "signals.json", {}).get("market") or {}, log)
    except Exception as e:                              # noqa: BLE001 - the morning news must still go out
        notes.append(f"Karen could not decide: {str(e)[:150]}")
        return
    karen.save(load(DATA / "quotes.json", {}).get("symbols", {}))
    known = {s["symbol"] for s in load(DATA / "watchlist.json", {}).get("stocks", [])}
    new = [by[s] for s in bought if s not in known]     # stocks the app does not show yet: add their prices and candles
    if new:
        write_watchlist(shown(stocks))
        for s in new:
            save(bars_file(s.symbol, s.yahoo), {"symbol": s.symbol, "updated": stamp(), "bars": bars[s.symbol]})
        old = load(DATA / "quotes.json", {})
        old.setdefault("symbols", {}).update({s.symbol: quote_of(bars[s.symbol]) for s in new})
        save(DATA / "quotes.json", old)


def run_morning():
    from .news import build_news
    ensure_news_check()
    notes = []
    run_karen(notes)
    out = build_news()
    write_meta("morning", notes + list(nf.NOTES)[-5:])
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
        mode = a.mode
        t = now()
        if mode == "eod" and t.weekday() < 5 and MARKET_OPEN <= t.time() < BARS_FINAL_AFTER:
            log("End-of-day run asked for during the session: doing a price run instead")
            mode = "intraday"                           # today's candle is not final yet
        if mode != "eod" and needs_eod():               # a missed or late end-of-day run is caught up first
            log("Catching up the end-of-day run")
            run_eod()
        {"eod": run_eod, "intraday": run_intraday, "orders": run_orders, "morning": run_morning}[mode]()
    except Exception:                                   # keep a record for the app, then fail the job
        write_meta(a.mode, ["FAILED: " + traceback.format_exc()[-600:]])
        raise


if __name__ == "__main__":
    sys.exit(main())
