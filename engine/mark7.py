"""Mark 7: steady momentum, resized once a month.

At the first close of each month Mark 7 ranks every liquid NSE stock (Veronica's list: Rs 25 crore or more a day over 20
sessions, price Rs 50 or more) that is above its 200-day EMA and whose yearly volatility is under MARK7_MAX_VOL. The score
is the average of the return from 126 to 21 sessions ago and from 252 to 21 sessions ago, divided by the volatility: strong
stocks that rose without wild swings, leaving out the last month. It holds the top MARK7_TOP and keeps a holding while it
ranks in the top MARK7_KEEP. Calmer stocks get more money (inverse volatility), at most MARK7_CAP in one stock and
MARK7_INVEST in all. While NIFTY is below its 200-day EMA on ranking day every size is halved. Orders fill at the next open.
No stop-loss, news check or self-correction: that is how it was tested.

Past-data test of 30 Dec 2026 (mark7-test/ on branch claude/project-thread-fyu15x, every NSE stock, after charges):
+106% in 2018-22 and +137% in 2023-26, against Vision's +132% and +34% and NIFTY's +72% and +40%.
"""
import math
import statistics

from .config import (COST_PCT, MARK7_CAP, MARK7_INVEST, MARK7_KEEP, MARK7_MAX_VOL, MARK7_MIN_CHANGE, MARK7_START, MARK7_TOP,
                     UNIVERSE_MIN_PRICE, UNIVERSE_MIN_TURNOVER)
from .indicators import ema
from .lineup_bt import clean
from .util import stamp

SKIP, SHORT, LONG = 21, 126, 252          # sessions: about 1, 6 and 12 months


def facts(bars):
    """(score, yearly volatility, 6-month part, 12-month part) of a stock at its last candle, or None if it may not be held."""
    if len(bars) <= LONG:
        return None
    c = [b[4] for b in bars]
    if c[-1] < UNIVERSE_MIN_PRICE or sum(b[4] * b[5] for b in bars[-20:]) / 20 < UNIVERSE_MIN_TURNOVER:
        return None
    if c[-1] <= ema(c, 200)[-1]:
        return None
    vol = statistics.stdev([c[i] / c[i - 1] - 1 for i in range(len(c) - SHORT, len(c))]) * math.sqrt(252)
    if not 0 < vol < MARK7_MAX_VOL:
        return None
    r6, r12 = c[-1 - SKIP] / c[-1 - SHORT] - 1, c[-1 - SKIP] / c[-1 - LONG] - 1
    return (r6 + r12) / 2 / vol, vol, r6, r12


def weights(vols, size=1.0):
    """Inverse volatility, none over MARK7_CAP; what the cap cuts off goes to the others. `size` 0.5 halves everything."""
    w, capped = [0.0] * len(vols), set()
    while len(capped) < len(vols):
        left = MARK7_INVEST - MARK7_CAP * len(capped)
        total = sum(1 / v for k, v in enumerate(vols) if k not in capped)
        for k, v in enumerate(vols):
            w[k] = MARK7_CAP if k in capped else left / v / total
        over = {k for k, x in enumerate(w) if x > MARK7_CAP + 1e-12}
        if not over:
            break
        capped |= over
    return [size * min(x, MARK7_CAP) for x in w]


def due(book, day: str) -> bool:
    """Has this month's ranking still to be made? The month in which the bot was added does not count."""
    return max((book.a.get("state") or {}).get("month") or "", MARK7_START) < day[:7]


def retry_exits(book, log=print):
    """A holding that had to go but did not trade at the open is offered again."""
    busy = {o["symbol"] for o in book.open_orders()}
    for sym in (book.a.get("state") or {}).get("leave") or []:
        p = book.a["positions"].get(sym)
        if p and sym not in busy:
            book.add_order(sym, "SELL", qty=p["qty"], source="bot", note="Left the ranking; it did not trade at the last open")
            log(f"Mark 7: selling {sym} again")


def rebalance(book, day: str, bars_by_sym: dict, bench_bars: list, log=print) -> dict:
    """Rank and queue the month's orders. Every list of candles must end on `day`, apart from a holding's."""
    st, pos = book.a.setdefault("state", {}), book.a["positions"]
    closes = [b[4] for b in bench_bars]
    calm = closes[-1] > ema(closes, 200)[-1]
    size = 1.0 if calm else 0.5
    F = {}
    for sym, bars in bars_by_sym.items():
        if bars and bars[-1][0] == day:
            f = facts(bars)
            if f:
                F[sym] = f
    order = sorted(F, key=lambda s: (-F[s][0], s))
    last = {s: bars_by_sym[s][-1][4] for s in F}
    equity = book.a["cash"] + sum(((bars_by_sym.get(s) or [[0] * 5])[-1][4] or p.get("ltp") or p["avg"]) * p["qty"] for s, p in pos.items())
    held = [s for s in order[:MARK7_KEEP] if s in pos]
    dear = []
    while True:                                         # a share that costs more than its place is passed over for the next in rank
        new = [s for s in order if s not in pos and s not in dear][:max(0, MARK7_TOP - len(held))]
        picks = held + new
        w = dict(zip(picks, weights([F[s][1] for s in picks], size)))
        more = [s for s in new if last[s] > w[s] * equity]
        if not more:
            break
        dear += more
    leave = [s for s in pos if s not in w]
    for o in book.open_orders():                        # an old order must not mix with the new ones
        book.cancel(o["id"], "Replaced by the monthly ranking")
    trims, adds, bought = [], [], []
    for s in leave:
        rank = f"number {order.index(s) + 1} now" if s in F else "it no longer passes the filters"
        book.add_order(s, "SELL", qty=pos[s]["qty"], source="bot", note=f"Out of the top {MARK7_KEEP}: {rank}")
    buys = []
    for s in picks:
        have = pos[s]["qty"] if s in pos else 0
        d = math.floor(w[s] * equity / last[s] + 1e-9) - have
        if not d or (have and abs(d) * last[s] < MARK7_MIN_CHANGE * equity):
            continue
        if d < 0:
            o = book.add_order(s, "SELL", qty=-d, source="bot", note=f"Resized to {100 * w[s]:.1f}% of the account")
            o["resize"] = True
            trims.append(s)
        else:
            buys.append((s, d, have))
    for s, d, have in buys:                             # after every sale, so that their money is there
        f = F[s]
        o = book.add_order(s, "BUY", qty=d, source="bot", rule="M7",
                           note=f"Resized to {100 * w[s]:.1f}% of the account" if have else
                           f"Rank {order.index(s) + 1} of {len(order)}: 6-month {100 * f[2]:+.0f}% and 12-month {100 * f[3]:+.0f}% (without the last month), yearly swing {100 * f[1]:.0f}%")
        o["fit"] = True                                 # short of cash after a higher open: buy as many as the cash allows
        if have:
            o["resize"] = True
        (adds if have else bought).append(s)
    st.update(month=day[:7], day=day, at=stamp(), calm=calm, ranked=len(order), leave=leave, bought=bought, resized=trims + adds, skipped=dear,
              top=[{"symbol": s, "rank": k + 1, "score": round(F[s][0], 2), "vol": round(100 * F[s][1]), "r6": round(100 * F[s][2]), "r12": round(100 * F[s][3]),
                    "weight": round(100 * w[s], 1) if s in w else None, "held": s in pos, "bought": s in bought} for k, s in enumerate(order[:MARK7_KEEP])])
    log(f"Mark 7 {day}: {len(order)} ranked, NIFTY {'above' if calm else 'below'} its 200-day EMA, sell {leave or 'none'}, buy {bought or 'none'}, resize {trims + adds or 'none'}")
    return {"sold": leave, "bought": bought}


def run(book, day: str, symbols, have: dict, bench_bars: list, fetch_bars, log=print) -> dict:
    """The end-of-day step. `symbols`: the liquid NSE stocks; `have`: finished candles already downloaded; fetch_bars(symbols)
    gets the rest. Returns {symbol: bars} of the new picks. Raises if too many prices are missing; it then ranks at the next close."""
    retry_exits(book, log)
    if not due(book, day):
        return {}
    syms = sorted(set(symbols) | set(book.a["positions"]))
    if len(symbols) < 200:
        raise RuntimeError(f"the stock list has only {len(symbols)} stocks; it ranks at the next close")
    bars = {s: have[s] for s in syms if have.get(s)}
    bars.update(fetch_bars([s for s in syms if s not in bars]))
    bars = {s: clean(s, [x for x in bars[s] if x[0] <= day and x[5] > 0]) for s in syms if bars.get(s)}
    lately = bench_bars[-min(4, len(bench_bars))][0]
    recent = [s for s, b in bars.items() if b and b[-1][0] >= lately]
    gone = [s for s in recent if bars[s][-1][0] != day]
    held = [s for s in gone if s in book.a["positions"]]
    if len(recent) < 200 or len(gone) > 0.1 * len(recent) or held:
        raise RuntimeError(f"prices of {day} are missing for {len(gone)} of {len(recent)} stocks"
                           + (f", among them its holding(s) {', '.join(held)}" if held else "") + "; it ranks at the next close")
    did = rebalance(book, day, bars, [b for b in bench_bars if b[0] <= day], log)
    return {s: bars[s] for s in did["bought"]}
