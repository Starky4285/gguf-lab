"""Friday: one compounding trade a day, watched every minute.

Friday starts with Rs 1,00,000 and makes at most one trade a session, with all its cash (profit included),
so gains compound. Long only, in and out the same day.

After the close (eod run)
  1  Score every buy signal from the day (rule strength, volume, RSI, daily range, trend, cautions).
  2  Keep only large, heavily traded stocks (average daily turnover over 20 sessions) with no red-flag
     news and no results or big company news in the last day.
  3  The best one becomes tomorrow's plan if its score clears FRIDAY_MIN_SCORE, else Friday holds cash.
  4  No plan after 3 losing trades in a row (it sits out one day), or when it is down 4% this week.

During the session (the watcher, every minute; the 30-minute runs and eod catch up if it stopped)
  5  Skip the day if it is on the event list (RBI policy, Budget...), NIFTY opened more than 1% down,
     or India VIX is high or jumped.
  6  The opening range is 9:15 to 9:45. From 9:45 to FRIDAY_ENTRY_UNTIL it buys when the price goes
     above that range's high. If the price first drops below the range's low, or never breaks out, it skips.
  7  Sell at +2% (target) or -1% (stop-loss). Once up 1%, the stop moves to the buy price.
  8  Anything still held at 15:15 is sold.

Everything runs on Yahoo's 1-minute candles and only on finished minutes, so a late or repeated run
gives the same result as a live one.
"""
import argparse
import datetime as dt
import json
import math
import re
import subprocess
import sys
import time
import urllib.parse

from . import news_finder as nf
from .config import (DATA, FRIDAY_BREAKEVEN_AT, FRIDAY_ENTRY_UNTIL, FRIDAY_EXIT, FRIDAY_LOSS_STREAK,
                     FRIDAY_MIN_SCORE, FRIDAY_MIN_TURNOVER, FRIDAY_NIFTY_GAP, FRIDAY_OR_END, FRIDAY_STOP,
                     FRIDAY_TARGET, FRIDAY_VIX_JUMP, FRIDAY_VIX_MAX, FRIDAY_WEEK_LOSS, IST, MARKET_OPEN)
from .correct import live
from .paper import Book
from .util import load, now, parse, r2, save, stamp

EVENTS_FILE = DATA / "friday_events.json"
NIFTY, VIX = "^NSEI", "^INDIAVIX"
RULE_BASE = {"R1": 40, "R2": 35, "R3": 25}
BIG_NEWS = re.compile(
    r"\b(q[1-4]\s*(fy\s*\d+\s*)?(results?|earnings|numbers|profit|net profit|preview)|quarterly\s+(results?|earnings)"
    r"|(results?|earnings)\s+(today|tomorrow|on|date|preview)|(posts?|reports?|declares?|announces?)\s+(\w+\s+){0,3}(results?|profit|loss)"
    r"|board\s+meeting|to\s+consider\s+(results?|fund\s*rais\w*|bonus|split|dividend)"
    r"|merger|demerger|acquisition|takeover|open offer|block deal|bulk deal|stake sale"
    r"|qip|rights issue|buyback|delist\w*)\b", re.I)
NOT_BIG = re.compile(r"\b(transcript|con-?call|earnings call|conference call|analyst meet|investor meet)\b", re.I)


def log(msg):
    print(f"{now():%H:%M:%S} Friday: {msg}", flush=True)


# ------------------------------------------------------------------------------------------------
# Scoring (after the close)
# ------------------------------------------------------------------------------------------------
def turnover(bars, n=20):
    """Average daily turnover (close x volume) in rupees over the last n finished sessions."""
    b = bars[-n:]
    return sum(x[4] * x[5] for x in b) / len(b) if b else 0.0


def score(a: dict) -> tuple:
    """Score 0-100 for a stock with at least one buy signal, and the parts that made it."""
    parts = []
    rules = sorted(b["rule"] for b in a["buy"])
    base = max(RULE_BASE.get(r, 20) for r in rules) + 10 * (len(rules) - 1)
    parts.append([f"{' + '.join(rules)} signal", base])
    vx = a.get("vol_x") or 0
    pts = round(min(vx, 3) / 3 * 20)
    parts.append([f"Volume {vx:.1f}x normal", pts])
    rsi = a.get("rsi")
    if rsi is not None:
        if 50 <= rsi < 68:
            parts.append([f"RSI {rsi:.0f}: strong, not stretched", 15])
        elif 68 <= rsi <= 75:
            parts.append([f"RSI {rsi:.0f}: getting stretched", 5])
        elif rsi > 75:
            parts.append([f"RSI {rsi:.0f}: overheated", -10])
    close, atr = a.get("close"), a.get("atr")
    if close and atr:
        ap = 100 * atr / close
        if 1.2 <= ap <= 4:
            parts.append([f"Daily range {ap:.1f}%: room for +2% without wild swings", 10])
        elif ap < 1.2:
            parts.append([f"Daily range {ap:.1f}%: may not move 2% in a day", -5])
        else:
            parts.append([f"Daily range {ap:.1f}%: swings widely for a 1% stop", -5])
    if a.get("ema50") and a.get("ema200") and close and close > a["ema50"] and close > a["ema200"]:
        parts.append(["Above its 50 and 200-day averages", 10])
    for c in a.get("cautions") or []:
        parts.append([c.split(":")[0].split(".")[0], -10])
    return max(0, min(100, sum(p[1] for p in parts))), parts


def big_news(stock, hours=24):
    """Results or other big company news in the last `hours` (or a board meeting coming up).
    Returns the headline, '' if none, or None if Google News could not be reached."""
    if stock.type != "stock" or not stock.search:
        return ""
    try:
        items = nf.google_news(stock, hours)
    except Exception:                                   # noqa: BLE001
        return None
    for it in items:
        title = nf.clean(it.title)
        if title and not nf.ROUNDUP.search(title) and nf.mentions(title, stock.terms) and BIG_NEWS.search(title) and not NOT_BIG.search(title):
            return title
    return ""


def next_weekday(day: dt.date) -> dt.date:
    d = day + dt.timedelta(days=1)
    while d.weekday() >= 5:
        d += dt.timedelta(days=1)
    return d


def events() -> dict:
    return {k: v for k, v in (load(EVENTS_FILE, {}).get("days") or {}).items()}


def state(book) -> dict:
    return book.a.setdefault("state", {"streak": 0, "week": None, "week_start_value": None, "paused_week": None})


def journal(book, day, status, text):
    j = book.a.setdefault("journal", [])
    j[:] = [x for x in j if x["date"] != day] + [{"date": day, "status": status, "text": text, "at": stamp()}]
    j.sort(key=lambda x: x["date"])
    del j[:-60]


def plan_next(book, sig_date, analyses, data, tickers, stock_by, news_flags, quotes):
    """Called by the eod run after the session `sig_date` is settled. Picks tomorrow's stock."""
    st = state(book)
    if (book.a.get("plan") or {}).get("after", "") >= sig_date:
        return                                          # already planned from this session
    nxt = next_weekday(dt.date.fromisoformat(sig_date)).isoformat()
    book.a["plan"] = None
    scored = []
    for sym, a in analyses.items():
        if not a["buy"]:
            continue
        s, parts = score(a)
        tk = tickers.get(sym)
        bars = [b for b in (data.get(tk) or {}).get("bars", []) if b[0] <= sig_date]
        scored.append({"symbol": sym, "yahoo": tk, "score": s, "parts": parts, "rule": sorted(b["rule"] for b in a["buy"])[0],
                       "turnover_cr": r2(turnover(bars) / 1e7), "close": a["close"]})
    scored.sort(key=lambda x: (-x["score"], -x["turnover_cr"]))
    book.a["candidates"] = {"date": sig_date, "for": nxt, "list": scored[:15]}

    def skip(text):
        journal(book, nxt, "no trade", text)
        log(f"{nxt}: {text}")

    if st.get("streak", 0) >= FRIDAY_LOSS_STREAK:
        st["streak"] = 0
        return skip(f"Sitting out after {FRIDAY_LOSS_STREAK} losing trades in a row.")
    week = dt.date.fromisoformat(nxt).isocalendar()[:2]
    if st.get("paused_week") == list(week):
        return skip(f"Down {100 * FRIDAY_WEEK_LOSS:.0f}% or more this week: resting until next week.")
    ev = events().get(nxt)
    if ev:
        return skip(f"{ev}: Friday stays out on such days.")
    pick, notes = None, []
    for c in scored:
        if c["score"] < FRIDAY_MIN_SCORE:
            break
        if c["turnover_cr"] * 1e7 < FRIDAY_MIN_TURNOVER:
            notes.append(f"{c['symbol']} trades too little (Rs {c['turnover_cr']:,.0f} crore a day)")
            continue
        stock = stock_by.get(c["symbol"])
        if stock:
            flags = news_flags(stock)
            if flags:
                notes.append(f"{c['symbol']}: {flags[0]['flag'].lower()} in the news")
                continue
            bn = big_news(stock)
            if bn:
                notes.append(f"{c['symbol']}: results or big news ({bn[:90]})")
                continue
            if flags is None or bn is None:
                notes.append(f"{c['symbol']}: news could not be checked")
                continue
        pick = c
        break
    if not pick:
        top = scored[0] if scored else None
        why = (f"No signal scored {FRIDAY_MIN_SCORE} or more (best: {top['symbol']} at {top['score']})." if top and top["score"] < FRIDAY_MIN_SCORE
               else "No buy signals today." if not top else "No stock passed the checks.")
        return skip(why + (" " + "; ".join(notes[:3]) + "." if notes else ""))
    o = book.add_order(pick["symbol"], "BUY", amount=None, source="bot", rule=pick["rule"],
                       note=f"Score {pick['score']} · {pick['rule']} signal on {sig_date} · buys above the 9:15-9:45 high")
    o["score"], o["plan_day"] = pick["score"], nxt
    book.a["plan"] = {"after": sig_date, "day": nxt, "symbol": pick["symbol"], "yahoo": pick["yahoo"],
                      "score": pick["score"], "parts": pick["parts"], "rule": pick["rule"], "order": o["id"],
                      "turnover_cr": pick["turnover_cr"], "status": "waiting", "note": "Waits for the 9:45 range check",
                      "skipped": notes[:5]}
    journal(book, nxt, "planned", f"{pick['symbol']} (score {pick['score']}): buy if it goes above the 9:15-9:45 high.")
    log(f"plan for {nxt}: {pick['symbol']} score {pick['score']}")


# ------------------------------------------------------------------------------------------------
# Minute step (during the session)
# ------------------------------------------------------------------------------------------------
def minute_bars(ticker, rng="5d"):
    """[(datetime IST, o, h, l, c)] 1-minute candles, plus the chart's meta."""
    last = None
    for host in ("query1", "query2"):
        url = (f"https://{host}.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(ticker, safe='')}"
               f"?range={rng}&interval=1m&includePrePost=false")
        try:
            res = json.loads(nf.http_get(url, tries=2).decode("utf-8"))["chart"]["result"][0]
            q = res["indicators"]["quote"][0]
            out = []
            for i, t in enumerate(res.get("timestamp") or []):
                c = q["close"][i]
                if c is None:
                    continue
                o, h, l = q["open"][i] or c, q["high"][i] or c, q["low"][i] or c
                out.append((dt.datetime.fromtimestamp(t, IST), o, h, l, c))
            return out, res.get("meta") or {}
        except Exception as e:                         # noqa: BLE001
            last = e
            time.sleep(1)
    raise RuntimeError(f"{ticker} 1-minute candles: {last}")


def at(day, t):
    return dt.datetime.combine(day, t, IST)


def finished(bars, day, t_now):
    """Candles of `day` whose minute has ended by t_now."""
    return [b for b in bars if b[0].date() == day and b[0] + dt.timedelta(minutes=1) <= t_now]


def _skip_order(book, plan, reason):
    o = book.find(plan["order"])
    if o and o["status"] == "open":
        o["status"], o["reason"] = "cancelled", reason
    plan["status"], plan["note"] = "skipped", reason
    journal(book, plan["day"], "skipped", f"{plan['symbol']}: {reason}")
    log(reason)


def _sell(book, sym, price, when, note):
    pos = book.a["positions"][sym]
    o = book.add_order(sym, "SELL", qty=pos["qty"], source="stop" if "stop" in note.lower() else "bot", note=note)
    buy = pos.get("buy_price") or pos["avg"]
    book.fill(o, price, when)
    tr = book.a["trades"][-1]
    tr["score"] = pos.get("score")
    st = state(book)
    # a loss is a trade that lost money after charges (a stop at the buy price still costs the charges)
    st["streak"] = st.get("streak", 0) + 1 if (tr.get("pnl") or 0) < 0 else 0
    return tr


def step(book, t_now=None, fetch=None, final=False):
    """Bring Friday up to date with every finished minute so far. Returns True if anything changed."""
    fetch = fetch or minute_bars
    t_now = t_now or now()
    plan = book.a.get("plan")
    held = list(book.a["positions"])
    active = bool(plan and plan["status"] in ("waiting", "watching", "bought"))
    if not held and not (active and plan["day"] <= t_now.date().isoformat()):
        return False
    day = dt.date.fromisoformat(plan["day"]) if active else parse(book.a["positions"][held[0]]["opened"]).date()
    if day < t_now.date():                             # catching up an earlier session (eod run next morning)
        t_now, final = at(day, dt.time(15, 31)), True
    if plan and not active:
        plan = None                                    # an old plan; only the holding is left to manage
    changed = False
    st = state(book)
    wk = list(day.isocalendar()[:2])
    if st.get("week") != wk:
        st["week"], st["week_start_value"] = wk, r2(book.a["cash"] + sum(p["avg"] * p["qty"] for p in book.a["positions"].values()))
        changed = True
    sym = plan["symbol"] if plan else held[0]
    tk = plan["yahoo"] if plan else book.a["positions"][sym].get("yahoo")
    bars, meta = fetch(tk)
    mine = finished(bars, day, t_now)
    book.a["feed"] = {"checked": stamp(), "last_candle": stamp(mine[-1][0]) if mine else None,
                      "delay_min": meta.get("exchangeDataDelayedBy"), "price": meta.get("regularMarketPrice")}
    if mine:
        pos = book.a["positions"].get(sym)
        if pos:
            pos["ltp"] = r2(mine[-1][4])
    if not mine:
        if (final or t_now >= at(day, dt.time(10, 30))) and plan and plan["status"] in ("waiting", "watching") and not held:
            nb, _ = fetch(NIFTY)
            if not [b for b in nb if b[0].date() == day]:
                nxt = next_weekday(day).isoformat()     # market holiday: the plan moves to the next weekday
                journal(book, plan["day"], "no trade", "Market closed")
                plan["day"] = nxt
                o = book.find(plan["order"])
                if o:
                    o["plan_day"] = nxt
                log(f"market closed on {day}; plan moved to {nxt}")
            else:
                _skip_order(book, plan, "No trading in this stock today")
            return True
        return changed
    done_until = dt.datetime.fromisoformat(book.a["last_bar"]) if book.a.get("last_bar") else None
    if done_until and done_until.date() != day:
        done_until = None

    if plan and plan["status"] in ("waiting", "watching") and not held:
        # market checks, once, after the opening range
        if plan["status"] == "waiting":
            if t_now < at(day, FRIDAY_OR_END):
                plan["note"] = "Waits for the 9:45 range check"
                return changed
            nb, _ = fetch(NIFTY)
            nd = [b for b in nb if b[0].date() == day]
            prev = [b for b in nb if b[0].date() < day]
            if nd and prev:
                gap = nd[0][1] / prev[-1][4] - 1
                plan["nifty_gap_pct"] = r2(100 * gap)
                if gap <= -FRIDAY_NIFTY_GAP:
                    _skip_order(book, plan, f"NIFTY opened {abs(100 * gap):.1f}% down")
                    return True
            try:
                vb, vmeta = fetch(VIX)
                vd = [b for b in vb if b[0].date() == day and b[0] < at(day, FRIDAY_OR_END) + dt.timedelta(minutes=1)]
                vprev = [b for b in vb if b[0].date() < day]
                if vd and vprev:
                    vix, vpc = vd[-1][4], vprev[-1][4]
                    plan["vix"], plan["vix_change_pct"] = r2(vix), r2(100 * (vix / vpc - 1))
                    if vix >= FRIDAY_VIX_MAX:
                        _skip_order(book, plan, f"India VIX is high ({vix:.1f})")
                        return True
                    if vix / vpc - 1 >= FRIDAY_VIX_JUMP:
                        _skip_order(book, plan, f"India VIX jumped {100 * (vix / vpc - 1):.0f}% today")
                        return True
            except Exception as e:                     # noqa: BLE001 - the trade can go ahead without it
                plan["vix_note"] = f"India VIX not available: {str(e)[:80]}"
            rng = [b for b in mine if b[0] < at(day, FRIDAY_OR_END)]
            if not rng:
                _skip_order(book, plan, "No opening range (no trades before 9:45)")
                return True
            plan["or_high"], plan["or_low"] = r2(max(b[2] for b in rng)), r2(min(b[3] for b in rng))
            plan["status"], plan["note"] = "watching", f"Buys above Rs {plan['or_high']:,.2f} until {FRIDAY_ENTRY_UNTIL:%H:%M}"
            changed = True
        # entry
        for b in mine:
            if b[0] < at(day, FRIDAY_OR_END) or (done_until and b[0] <= done_until):
                continue
            if b[0] >= at(day, FRIDAY_ENTRY_UNTIL):
                _skip_order(book, plan, f"Did not go above the 9:15-9:45 high (Rs {plan['or_high']:,.2f}) by {FRIDAY_ENTRY_UNTIL:%H:%M}")
                book.a["last_bar"] = stamp(b[0])
                return True
            if b[3] < plan["or_low"] and b[2] <= plan["or_high"]:
                _skip_order(book, plan, f"Fell below the 9:15-9:45 low (Rs {plan['or_low']:,.2f}) before breaking out")
                book.a["last_bar"] = stamp(b[0])
                return True
            if b[2] > plan["or_high"]:
                price = max(b[1], plan["or_high"] + 0.05)
                o = book.find(plan["order"])
                qty = math.floor(live("friday")["size"] * book.a["cash"] / (price * (1 + book.cost)))
                if qty < 1:
                    _skip_order(book, plan, "Not enough cash for one share")
                    return True
                o["qty"], o["amount"] = qty, None
                if book.fill(o, price, b[0]):
                    pos = book.a["positions"][plan["symbol"]]
                    pos.update(stop=r2(price * (1 - FRIDAY_STOP)), target=r2(price * (1 + FRIDAY_TARGET)),
                               buy_price=r2(price), score=plan["score"], yahoo=plan["yahoo"])
                    book.a["trades"][-1]["score"] = plan["score"]
                    plan["status"], plan["note"] = "bought", f"Bought {qty} at Rs {price:,.2f}"
                    journal(book, plan["day"], "bought", f"{plan['symbol']}: bought {qty} at Rs {price:,.2f} at {b[0]:%H:%M}")
                    log(f"bought {qty} {plan['symbol']} at {price:.2f} ({b[0]:%H:%M})")
                    # The rest of the buy minute. The candle's low may have come before the buy, so the
                    # stop only counts when it is certain: bought at the candle's open, or closed below it.
                    sold = None
                    if b[4] <= pos["stop"] or (price == b[1] and b[3] <= pos["stop"]):
                        sold = _sell(book, plan["symbol"], pos["stop"], b[0], f"Stop-loss {100 * FRIDAY_STOP:.0f}%")
                    elif b[2] >= pos["target"]:
                        sold = _sell(book, plan["symbol"], pos["target"], b[0], f"Target +{100 * FRIDAY_TARGET:.0f}%")
                    if sold:
                        plan["status"] = "done"
                        plan["note"] = f"{sold['reason']}: sold at Rs {sold['price']:,.2f} ({sold['pnl_pct']:+.2f}% after charges)"
                        journal(book, plan["day"], "sold", f"{plan['symbol']}: {plan['note']}")
                        log(f"sold {plan['symbol']}: {sold['reason']} at {sold['price']:.2f}")
                book.a["last_bar"] = stamp(b[0])
                done_until = b[0]
                changed = True
                break
            book.a["last_bar"] = stamp(b[0])
            changed = True

    if sym in book.a["positions"]:
        pos = book.a["positions"][sym]
        buy = pos.get("buy_price") or pos["avg"]
        for b in mine:
            if done_until and b[0] <= done_until:
                continue
            tm, o_, h, l, c = b
            stop, target = pos["stop"], pos.get("target") or buy * (1 + FRIDAY_TARGET)
            sold = None
            if tm >= at(day, FRIDAY_EXIT):
                sold = _sell(book, sym, o_, tm, f"Hard close at {FRIDAY_EXIT:%H:%M}")
            elif o_ <= stop:
                sold = _sell(book, sym, o_, tm, "Stop-loss (opened below the stop)" if stop < buy else "Stop at the buy price")
            elif l <= stop:
                sold = _sell(book, sym, stop, tm, f"Stop-loss {100 * FRIDAY_STOP:.0f}%" if stop < buy - 1e-9 else "Stop at the buy price")
            elif o_ >= target:
                sold = _sell(book, sym, o_, tm, f"Target +{100 * FRIDAY_TARGET:.0f}%")
            elif h >= target:
                sold = _sell(book, sym, target, tm, f"Target +{100 * FRIDAY_TARGET:.0f}%")
            elif h >= buy * (1 + FRIDAY_BREAKEVEN_AT) and stop < buy:
                pos["stop"] = r2(buy)
                log(f"up {100 * FRIDAY_BREAKEVEN_AT:.0f}%: stop moved to the buy price {buy:.2f}")
            book.a["last_bar"] = stamp(tm)
            changed = True
            if sold:
                if plan:
                    plan["status"] = "done"
                    plan["note"] = f"{sold['reason']}: sold at Rs {sold['price']:,.2f} ({sold['pnl_pct']:+.2f}% after charges)"
                    journal(book, plan["day"], "sold", f"{sym}: {plan['note']}")
                log(f"sold {sym}: {sold['reason']} at {sold['price']:.2f}")
                break
        else:
            if final and sym in book.a["positions"] and mine and mine[-1][0] >= at(day, dt.time(15, 0)):
                # the watcher and the 30-minute runs missed the 15:15 candle: sell at the last price seen
                last = mine[-1]
                sold = _sell(book, sym, last[4], last[0], f"Hard close at {FRIDAY_EXIT:%H:%M} (late)")
                if plan:
                    plan["status"], plan["note"] = "done", f"Sold at the close of the day at Rs {sold['price']:,.2f}"
                    journal(book, plan["day"], "sold", f"{sym}: {plan['note']}")
                changed = True
    if not book.a["positions"]:
        check_week(book)
    return changed


def check_week(book):
    st = state(book)
    start = st.get("week_start_value")
    if start and book.a["cash"] <= start * (1 - FRIDAY_WEEK_LOSS) and st.get("week"):
        st["paused_week"] = st["week"]


# ------------------------------------------------------------------------------------------------
# Watcher: one GitHub Actions run from about 9:25 to 15:20 IST
# ------------------------------------------------------------------------------------------------
def save_book(book):
    """Value the account from the last price seen, then write it."""
    pos = book.a["positions"]
    quotes = {s: {"ltp": p.get("ltp") or p["avg"]} for s, p in pos.items()}
    book.save(quotes)


def commit(msg="friday"):
    r = subprocess.run(["bash", ".github/scripts/commit.sh", msg], capture_output=True, text=True)
    log((r.stdout + r.stderr).strip().splitlines()[-1] if (r.stdout + r.stderr).strip() else "saved")


def watch(until=dt.time(15, 20), max_minutes=348, push=True):
    started = time.monotonic()
    last_push, last_sig = 0.0, None
    log("watcher started")
    while True:
        t = now()
        if t.weekday() >= 5 or t.time() >= until:
            log("market day over")
            break
        if (time.monotonic() - started) / 60 > max_minutes:
            log("watcher reached its time limit")
            return 3
        book = Book("friday")
        plan = book.a.get("plan")
        if not book.a["positions"] and not (plan and plan["status"] in ("waiting", "watching", "bought") and plan["day"] <= t.date().isoformat()):
            if t.time() >= MARKET_OPEN:
                log("nothing to watch today")
                try:
                    probe()                             # still note how fresh Yahoo's prices are
                except Exception as e:                  # noqa: BLE001
                    log(f"probe failed: {e}")
                break
        changed = False
        if t.time() >= MARKET_OPEN:
            try:
                changed = step(book)
            except Exception as e:                     # noqa: BLE001 - Yahoo hiccup: try again next minute
                log(f"check failed: {e}")
        book.a["heartbeat"] = stamp()
        save_book(book)
        if t.time() >= MARKET_OPEN and t.minute == 50:
            try:
                probe()                                 # once an hour: how fresh Yahoo's prices are
            except Exception as e:                      # noqa: BLE001
                log(f"probe failed: {e}")
        sig = json.dumps([book.a.get("plan"), book.a["positions"], len(book.a["trades"])], sort_keys=True, default=str)
        if push and (sig != last_sig or time.monotonic() - last_push > 300):
            commit("friday")
            last_push, last_sig = time.monotonic(), sig
        time.sleep(max(5, 62 - now().second))          # just after each minute's candle closes
    if push:
        book = Book("friday")
        book.a["heartbeat"] = stamp()
        save_book(book)
        commit("friday")
    return 0


def probe():
    """Print what Yahoo says about its NSE feed delay (run any time)."""
    out = {}
    for tk in ("RELIANCE.NS", NIFTY, VIX):
        try:
            bars, meta = minute_bars(tk, "1d")
            lag = (now() - bars[-1][0]).total_seconds() / 60 if bars else None
            out[tk] = {"delay_min": meta.get("exchangeDataDelayedBy"), "exchange": meta.get("fullExchangeName") or meta.get("exchangeName"),
                       "price": meta.get("regularMarketPrice"), "last_candle": stamp(bars[-1][0]) if bars else None,
                       "minutes_since_last_candle": r2(lag), "candles": len(bars)}
        except Exception as e:                         # noqa: BLE001
            out[tk] = {"error": str(e)[:200]}
    print(json.dumps(out, indent=1))
    save(DATA / "feed_probe.json", {"checked": stamp(), "feeds": out})


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["watch", "probe", "step"], default="watch")
    a = ap.parse_args(argv)
    if a.mode == "probe":
        probe()
        return 0
    if a.mode == "step":
        b = Book("friday")
        step(b)
        save_book(b)
        return 0
    return watch()


if __name__ == "__main__":
    sys.exit(main())
