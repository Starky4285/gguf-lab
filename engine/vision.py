"""Vision: monthly momentum rotation.

Once a month Vision ranks every qualified stock (watchlist + liquid NIFTY 500) that is above its 200-day
EMA by the average of its 6-month and 12-month return, and holds the top VISION_TOP in equal amounts.
A holding is kept while it stays in the top VISION_KEEP; the rest are sold and replaced. While NIFTY is
below its 200-day EMA it sells everything and waits in cash. Orders are placed after the close and fill
at the next open, like Jarvis's. No stop-losses: the monthly re-ranking is the exit.

In the 4-year backtest (engine/backtest.py) this was the only strategy that beat NIFTY. That test used
today's stock lists, which flatters it, so this account is the real test.
"""
from .config import (COST_PCT, VISION_KEEP, VISION_LONG, VISION_SHORT, VISION_TOP)
from .indicators import ema
from .universe import qualified
from .util import stamp


def rank(bars_by_sym: dict, analyses: dict) -> list:
    """[(score, symbol)] best first. `analyses` limits it to stocks that qualified today."""
    out = []
    for sym, a in analyses.items():
        bars = bars_by_sym.get(sym) or []
        if len(bars) <= VISION_LONG or not a.get("ema200") or a["close"] < a["ema200"] or not qualified(bars):
            continue
        c = bars[-1][4]
        s6, s12 = bars[-1 - VISION_SHORT][4], bars[-1 - VISION_LONG][4]
        if s6 > 0 and s12 > 0:
            out.append(((c / s6 + c / s12) / 2 - 1, sym))
    out.sort(reverse=True)
    return out


def rebalance(book, sig_date: str, bars_by_sym: dict, analyses: dict, bench_bars: list, log=print):
    """Called by the end-of-day run. Acts once per calendar month (and on its very first run)."""
    st = book.a.setdefault("state", {"month": None})
    month = sig_date[:7]
    if st.get("month") == month:
        return None
    closes = [b[4] for b in bench_bars]
    e200 = ema(closes, 200)[-1] if closes else None
    risk_on = bool(e200 and closes[-1] > e200)
    ranked = rank(bars_by_sym, analyses)
    if risk_on and not ranked:
        log("Vision: no stock has a year of candles yet; it tries again at the next close")
        return None
    order = [s for _, s in ranked]
    score = {s: round(100 * v, 1) for v, s in ranked}
    pos = book.a["positions"]
    pending = {o["symbol"] for o in book.open_orders()}
    stay = set(order[:VISION_KEEP]) if risk_on else set()
    sold, bought = [], []
    for sym, p in list(pos.items()):
        if sym in stay or sym in pending:
            continue
        why = "NIFTY is below its 200-day EMA: waiting in cash" if not risk_on else "Dropped out of the top %d by momentum" % VISION_KEEP
        book.add_order(sym, "SELL", qty=p["qty"], source="bot", note=why)
        sold.append(sym)
    if risk_on:
        staying = [s for s in pos if s in stay]
        equity = book.a["cash"] + sum((analyses.get(s, {}).get("close") or p.get("ltp") or p["avg"]) * p["qty"] for s, p in pos.items())
        amount = round(0.98 * equity / VISION_TOP / (1 + COST_PCT), 2)   # a little room for a higher open
        for sym in order:
            if len(staying) + len(bought) >= VISION_TOP:
                break
            if sym in pos or sym in pending or analyses[sym]["close"] > amount:
                continue
            book.add_order(sym, "BUY", amount=amount, source="bot", rule="MOM",
                           note=f"Momentum rank {order.index(sym) + 1}: 6- and 12-month return average {score[sym]:+.1f}%")
            bought.append(sym)
    st.update(month=month, last=sig_date, risk_on=risk_on, at=stamp(),
              top=[{"symbol": s, "score": score[s]} for s in order[:VISION_KEEP]])
    log(f"Vision {month}: market {'on' if risk_on else 'off'}, sell {sold or 'none'}, buy {bought or 'none'}")
    return {"sold": sold, "bought": bought, "risk_on": risk_on}
