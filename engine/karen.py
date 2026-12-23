"""Karen: trades on what others do and say, not on the bots' own chart signals.

Before the open (the 07:37 run) she adds up the outside calls of the last KAREN_CALL_DAYS days for each stock
(engine/calls.py): insiders buying their own company 3 points, a broker upgrade 3, a broker starting with "buy" 2,
Rs 50 crore or more of net fund buying 2, a raised target 1, a cut target -1, a downgrade -3. With
KAREN_BUY_SCORE points or more she buys Rs 10,000 at the open, best scores first, if the stock is liquid, has not
already run away, has no red-flag news, and NIFTY is above its 50-day EMA (the same market filter as Jarvis).

She sells at a stop 3 x ATR below the buy price, after KAREN_HOLD_DAYS sessions, on serious bad news, or when
brokers turn against the stock. Selling by insiders or funds is shown but costs no points: in the event study
(engine/karen_study.py) those stocks did not do worse afterwards. Broker calls could not be tested on past data.
"""
import datetime as dt

from .config import (COST_PCT, KAREN_BUY_SCORE, KAREN_CALL_DAYS, KAREN_FUND_MIN, KAREN_INSIDER_MIN, KAREN_MAX_NEW, KAREN_MAX_POSITIONS,
                     KAREN_MAX_RUN, KAREN_MIN_TURNOVER, KAREN_POINTS, KAREN_STOP_ATR, KAREN_TRADE_AMOUNT, UNIVERSE_MIN_PRICE)
from .correct import live
from .indicators import atr
from .util import now, parse, r2, stamp

MAX_TARGET_POINTS = 2                     # several raised targets together count for at most this much


def score(calls):
    """(points, the calls that gave them) for one stock's calls."""
    points, used = 0, []
    buys = [c for c in calls if c["kind"] == "insider_buy"]
    net = sum(c["value"] for c in buys) - sum(c["value"] for c in calls if c["kind"] == "insider_sell")
    if buys and net >= KAREN_INSIDER_MIN:
        points += KAREN_POINTS["insider_buy"]
        used += buys
    funds = {}
    for c in calls:                                     # the same day's deals can be in both the bulk and the block list
        if c["kind"] in ("fund_buy", "fund_sell"):
            v = c["value"] if c["kind"] == "fund_buy" else -c["value"]
            day = c["time"][:10]
            funds[day] = v if day not in funds or abs(v) > abs(funds[day]) else funds[day]
    if sum(funds.values()) >= KAREN_FUND_MIN:
        points += KAREN_POINTS["fund_buy"]
        used += [c for c in calls if c["kind"] == "fund_buy"]
    best, targets = {}, {}
    for c in calls:                                     # one view per broker: the strongest counts
        p = KAREN_POINTS.get(c["kind"], 0)
        if c["source"] != "broker" or not p:
            continue
        side = best if c["kind"] in ("upgrade", "initiate", "downgrade") else targets
        if abs(p) > abs(side.get(c["house"], (0, None))[0]):
            side[c["house"]] = (p, c)
    points += sum(p for p, _ in best.values())
    t = sum(p for h, (p, _) in targets.items() if h not in best)
    points += max(-MAX_TARGET_POINTS, min(MAX_TARGET_POINTS, t))
    used += [c for _, c in best.values()] + [c for h, (_, c) in targets.items() if h not in best]
    return points, used


def decide(book, calls, stocks, bars_of, news_flags, market, log=print):
    """Place the day's orders (once a day). Returns (symbols bought, candles by symbol)."""
    t = now()
    st = book.a.setdefault("state", {})
    if st.get("date") == t.date().isoformat():
        return [], {}
    pos = book.a["positions"]
    by = {}
    for c in calls:
        by.setdefault(c["symbol"], []).append(c)

    # sales: brokers turned against a holding after it was bought
    for sym, p in list(pos.items()):
        later = [c for c in by.get(sym, []) if c["source"] == "broker" and parse(c["time"]) > parse(p["opened"])]
        pts, used = score(later)
        if pts <= -KAREN_BUY_SCORE and not any(o["symbol"] == sym and o["side"] == "SELL" for o in book.open_orders()):
            worst = min(used, key=lambda c: KAREN_POINTS[c["kind"]])
            book.add_order(sym, "SELL", qty=p["qty"], source="bot", note=f"Brokers turned against it: {worst['text'][:120]}")

    since = t - dt.timedelta(days=KAREN_CALL_DAYS)
    done = set(st.get("used", []))                      # calls already traded on: never the reason for a second buy
    ranked = []
    for sym, cs in by.items():
        pts, used = score([c for c in cs if parse(c["time"]) >= since])
        fresh = [c for c in used if KAREN_POINTS[c["kind"]] > 0 and c["id"] not in done]
        if pts > 0 and fresh:
            ranked.append({"symbol": sym, "points": pts, "why": [c["text"] for c in used][:4], "calls": used})
    ranked.sort(key=lambda r: (-r["points"], -sum(c["source"] == "insider" for c in r["calls"]), r["symbol"]))
    cands = [r for r in ranked if r["points"] >= KAREN_BUY_SCORE]
    bars = bars_of([r["symbol"] for r in cands]) if cands else {}

    leaving = {o["symbol"] for o in book.open_orders() if o["side"] == "SELL"}
    pending = {o["symbol"] for o in book.open_orders() if o["side"] == "BUY"}
    slots = KAREN_MAX_POSITIONS - len(pos) + len(leaving & set(pos)) - len(pending)
    cash = book.a["cash"] - len(pending) * KAREN_TRADE_AMOUNT * (1 + COST_PCT)
    cash += sum(0.95 * (pos[s].get("ltp") or pos[s]["avg"]) * pos[s]["qty"] for s in leaving if s in pos)
    size = KAREN_TRADE_AMOUNT * live("karen")["size"]   # half while she corrects herself (engine/correct.py)
    need = size * (1 + COST_PCT)
    bought = []
    for r in ranked:
        sym, b = r["symbol"], bars.get(r["symbol"]) or []
        reason = None
        if r["points"] < KAREN_BUY_SCORE:
            reason = f"{r['points']} of {KAREN_BUY_SCORE} points needed"
        elif sym in pos or sym in pending:
            reason = "Already held"
        elif market.get("ok") is False:
            reason = "NIFTY is below its 50-day EMA: no new buys"
        elif len(b) < 30:
            reason = "No price history"
        else:
            close = b[-1][4]
            first = min(c["time"][:10] for c in r["calls"])
            before = [x for x in b if x[0] < first]
            run = close / before[-1][4] - 1 if before else 0
            r["close"], r["run_pct"] = close, r2(100 * run)
            if sum(x[4] * x[5] for x in b[-20:]) / 20 < KAREN_MIN_TURNOVER or close < UNIVERSE_MIN_PRICE:
                reason = "Too thinly traded or too cheap a share"
            elif close * (1 + COST_PCT) > size:
                reason = "One share costs more than a whole buy"
            elif run > KAREN_MAX_RUN:
                reason = f"Already up {100 * run:.0f}% since the call"
            elif len(bought) >= KAREN_MAX_NEW:
                reason = f"Only {KAREN_MAX_NEW} new buys a day"
            elif slots <= 0 or cash < need:
                reason = "No free slot or cash"
            else:
                flags = news_flags(stocks[sym])
                if flags:
                    reason = f"News check: {flags[0]['flag']}: {flags[0]['title']}"
        r["action"], r["reason"] = ("skip", reason) if reason else ("buy", None)
        if not reason:
            a = atr([x[2] for x in b], [x[3] for x in b], [x[4] for x in b], 14)[-1]
            book.add_order(sym, "BUY", amount=size, source="bot", rule="CALL",
                           stop_atr=r2(KAREN_STOP_ATR * a) if a else None, note=f"{r['points']} points: {'; '.join(r['why'])[:220]}")
            bought.append(sym)
            slots, cash = slots - 1, cash - need
            done |= {c["id"] for c in r["calls"]}
    alive = {c["id"] for c in calls}
    st.update(date=t.date().isoformat(), at=stamp(), used=sorted(done & alive), market_ok=market.get("ok"),
              ranked=[{k: v for k, v in r.items() if k != "calls"} for r in ranked[:25]])
    log(f"Karen: {len(ranked)} stocks with good calls, {len(cands)} with enough points, buys {bought or 'none'}")
    return bought, bars
