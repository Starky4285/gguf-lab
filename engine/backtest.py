"""Backtest of the bots' rules and of new strategy ideas on past daily candles.

    python -m engine.backtest                 5 years, watchlist and NIFTY 500 (downloads from Yahoo)
    python -m engine.backtest --local         only the candles already saved in docs/data/bars (quick check)

What it tests
  Signals    the R1/R2/R3 rules exactly as engine/signals.py has them, with the bots' stop-loss and exits,
             plus a few variations (one rule at a time, a market filter, a longer holding limit).
  Momentum   once a month hold the 10 strongest stocks (average of the 6- and 12-month return), in equal
             amounts; cash while NIFTY is below its 200-day average.
  Pullback   buy a stock in a long-term uptrend after a sharp short dip (2-day RSI below 10), sell on the
             first close above the 5-day average, after 10 sessions, or at a 3 x ATR stop.

How it fills (same as the live engine): a signal on a finished daily candle buys at the next session's
open; a stop-loss sells at the stop, or at the open if the day opens below it; other exits sell at the
next open. Charges are COST_PCT a side. Each strategy runs as a Rs 1 lakh account with 10 equal slots.

Limits to keep in mind: the stock lists are today's lists (stocks that dropped out or were delisted are
missing, which flatters every result), and Yahoo's candles have gaps. A past result is not a forecast.

Reports: docs/data/backtest/report.md and report.json
"""
import argparse
import csv
import io
import json
import statistics
import sys
from concurrent.futures import ThreadPoolExecutor

from . import news_finder as nf
from .config import BARS, COST_PCT, DATA, MAX_HOLD_DAYS, MIN_HOLD_FOR_EMA_EXIT, STOP_ATR_MULT, WATCHLIST_CSV
from .indicators import atr, ema, macd, rsi
from .prices import chart
from .signals import _divergence
from .util import load, save, stamp

OUT = DATA / "backtest"
CAPITAL, SLOTS = 100_000.0, 10
MIN_TURNOVER, MIN_PRICE = 25e7, 50.0      # "qualified": Rs 25 crore a day over 20 sessions, price Rs 50+
LISTS = [("NIFTY 500", "https://niftyindices.com/IndexConstituent/ind_nifty500list.csv"),
         ("NIFTY 500", "https://www.niftyindices.com/IndexConstituent/ind_nifty500list.csv")]
RULE_ORDER = {"R1": 0, "R2": 1, "R3": 2}


def log(msg):
    print(msg, flush=True)


# ------------------------------------------------------------------------------------------------
# Data
# ------------------------------------------------------------------------------------------------
def nifty500():
    """[(symbol, company name, industry)] or [] if the list cannot be read."""
    for name, url in LISTS:
        try:
            rows = list(csv.DictReader(io.StringIO(nf.http_get(url, tries=2).decode("utf-8-sig"))))
            out = []
            for r in rows:
                r = {(k or "").strip().lower(): (v or "").strip() for k, v in r.items()}
                if r.get("symbol") and r.get("series", "EQ") in ("EQ", ""):
                    out.append((r["symbol"].upper(), r.get("company name") or r["symbol"], r.get("industry") or ""))
            if len(out) >= 300:
                return out
        except Exception as e:                         # noqa: BLE001
            log(f"list not reachable: {url}: {e}")
    return []


def download(tickers, rng, workers=6):
    out = {}

    def one(t):
        try:
            return t, chart(t, rng)["bars"]
        except Exception:                              # noqa: BLE001
            return t, None

    with ThreadPoolExecutor(workers) as ex:
        for t, bars in ex.map(one, tickers):
            if bars and len(bars) >= 260:
                out[t] = bars
    return out


class Series:
    """One stock's candles with every indicator worked out once."""

    def __init__(self, sym, bars):
        self.sym, self.bars = sym, bars
        self.d = [b[0] for b in bars]
        self.o = [b[1] for b in bars]
        self.h = [b[2] for b in bars]
        self.l = [b[3] for b in bars]
        self.c = [b[4] for b in bars]
        self.v = [b[5] for b in bars]
        c = self.c
        self.e20, self.e50, self.e200 = ema(c, 20), ema(c, 50), ema(c, 200)
        self.rsi, self.rsi2 = rsi(c), rsi(c, 2)
        _, _, self.hist = macd(c)
        self.atr = atr(self.h, self.l, c)
        self.idx = {d: i for i, d in enumerate(self.d)}
        n = len(c)
        self.volx, self.turn, self.sma5 = [None] * n, [None] * n, [None] * n
        tv = [c[i] * self.v[i] for i in range(n)]
        for i in range(20, n):
            va = sum(self.v[i - 20:i]) / 20
            self.volx[i] = self.v[i] / va if va else None
            self.turn[i] = sum(tv[i - 19:i + 1]) / 20
        for i in range(4, n):
            self.sma5[i] = sum(c[i - 4:i + 1]) / 5

    def liquid(self, i):
        return self.turn[i] is not None and self.turn[i] >= MIN_TURNOVER and self.c[i] >= MIN_PRICE

    def rules(self, i):
        """Buy rules true on candle i: the same tests as engine/signals.analyse."""
        c, e20, e50, e200, r, hist, vx = self.c, self.e20, self.e50, self.e200, self.rsi, self.hist, self.volx[i]
        out = []
        if i < 69:
            return out
        if e50[i - 1] is not None and c[i - 1] < e50[i - 1] and vx and vx >= 2 and e20[i - 1] is not None \
                and c[i] > e20[i] and c[i - 1] <= e20[i - 1] and _divergence(c, r, i):
            out.append("R1")
        if e20[i] and e50[i] and r[i] is not None and c[i] > max(c[i - 55:i]) and vx and vx >= 1.5 \
                and e20[i] > e50[i] and r[i] < 80:
            out.append("R2")
        if e200[i] and e50[i] and hist[i] is not None and hist[i - 1] is not None \
                and c[i] > e200[i] and e50[i] > e200[i] and hist[i - 1] < 0 <= hist[i]:
            out.append("R3")
        return out


# ------------------------------------------------------------------------------------------------
# Trades for one stock
# ------------------------------------------------------------------------------------------------
def net(entry, exit_):
    return exit_ * (1 - COST_PCT) / (entry * (1 + COST_PCT)) - 1


def swing_trades(s, start, rules=("R1", "R2", "R3"), max_hold=MAX_HOLD_DAYS, ok=None, liquid_only=False):
    """The bots' trades in one stock. `ok(date)` is an optional market filter for new buys."""
    out, n, i = [], len(s.c), max(70, start)
    while i < n - 1:
        rs = [r for r in s.rules(i) if r in rules]
        if not rs or not s.atr[i] or (ok and not ok(s.d[i])) or (liquid_only and not s.liquid(i)):
            i += 1
            continue
        e = i + 1
        entry = s.o[e]
        stop = entry - STOP_ATR_MULT * s.atr[i]
        j, px, why = e, None, None
        while j < n:
            if j > e and s.o[j] < stop:
                px, why = s.o[j], "stop"
                break
            if s.l[j] <= stop:
                px, why = stop, "stop"
                break
            days = j - e
            if j + 1 < n and days >= max_hold:
                j, px, why = j + 1, s.o[j + 1], "time"
                break
            if j + 1 < n and days >= MIN_HOLD_FOR_EMA_EXIT and s.e20[j] and s.c[j] < s.e20[j]:
                j, px, why = j + 1, s.o[j + 1], "ema"
                break
            j += 1
        if px is None:
            j, px, why = n - 1, s.c[n - 1], "open"
        out.append({"sym": s.sym, "rule": sorted(rs)[0], "in": s.d[e], "out": s.d[j], "ret": net(entry, px),
                    "why": why, "rank": (RULE_ORDER[sorted(rs)[0]], -(s.volx[i] or 0))})
        i = j + 1
    return out


def pullback_trades(s, start, liquid_only=False):
    out, n, i = [], len(s.c), max(205, start)
    while i < n - 1:
        if not (s.e200[i] and s.c[i] > s.e200[i] and s.rsi2[i] is not None and s.rsi2[i] < 10 and s.atr[i]
                and (s.liquid(i) or not liquid_only)):
            i += 1
            continue
        e = i + 1
        entry = s.o[e]
        stop = entry - 3 * s.atr[i]
        j, px, why = e, None, None
        while j < n:
            if j > e and s.o[j] < stop:
                px, why = s.o[j], "stop"
                break
            if s.l[j] <= stop:
                px, why = stop, "stop"
                break
            if j + 1 < n and s.sma5[j] and s.c[j] > s.sma5[j]:
                j, px, why = j + 1, s.o[j + 1], "bounce"
                break
            if j + 1 < n and j - e >= 10:
                j, px, why = j + 1, s.o[j + 1], "time"
                break
            j += 1
        if px is None:
            j, px, why = n - 1, s.c[n - 1], "open"
        out.append({"sym": s.sym, "rule": "PB", "in": s.d[e], "out": s.d[j], "ret": net(entry, px), "why": why,
                    "rank": (s.rsi2[i],)})
        i = j + 1
    return out


# ------------------------------------------------------------------------------------------------
# Accounts
# ------------------------------------------------------------------------------------------------
def slot_account(trades, days):
    """A Rs 1 lakh account with 10 equal slots of Rs 10,000 (no compounding, like Jarvis). Each day the
    best-ranked new signals take the free slots; the rest are missed. Profit is booked when a trade ends."""
    by_in = {}
    for t in trades:
        by_in.setdefault(t["in"], []).append(t)
    open_, taken, pnl, curve = [], [], 0.0, []
    size = CAPITAL / SLOTS
    for d in days:
        for t in [t for t in open_ if t["out"] <= d]:
            open_.remove(t)
            pnl += size * t["ret"]
        for t in sorted(by_in.get(d, []), key=lambda t: t["rank"]):
            if len(open_) < SLOTS and all(o["sym"] != t["sym"] for o in open_):
                open_.append(t)
                taken.append(t)
        curve.append((d, CAPITAL + pnl))
    return taken, curve


def momentum_account(S, days, nifty_ok, top=10, keep=20):
    """Monthly rotation into the strongest stocks, valued every day."""
    cash, hold, curve, trades = CAPITAL, {}, [], 0          # hold: sym -> shares
    last_month = None

    def price(sym, d, field="c"):
        s = S[sym]
        i = s.idx.get(d)
        if i is None:                                       # no candle that day: last one before it
            i = max((k for k, x in enumerate(s.d) if x <= d), default=None) if s.d[0] <= d else None
            return s.c[i] if i is not None else None
        return s.o[i] if field == "o" else s.c[i]

    for k, d in enumerate(days):
        month = d[:7]
        if last_month is not None and month != last_month and k > 0:
            prev = days[k - 1]                              # rank on yesterday's close, trade at today's open
            ranked = []
            for sym, s in S.items():
                i = s.idx.get(prev)
                if i is None or i < 252 or not s.liquid(i) or not s.e200[i] or s.c[i] < s.e200[i] or d not in s.idx:
                    continue
                ranked.append(((s.c[i] / s.c[i - 126] + s.c[i] / s.c[i - 252]) / 2 - 1, sym))
            ranked.sort(reverse=True)
            order = [sym for _, sym in ranked]
            risk_on = nifty_ok(prev)
            stay = set(order[:keep]) if risk_on else set()
            for sym in [x for x in hold if x not in stay]:
                p = price(sym, d, "o")
                if p:
                    cash += hold.pop(sym) * p * (1 - COST_PCT)
                    trades += 1
            if risk_on:
                want = [x for x in order[:top] if x not in hold][:max(0, top - len(hold))]
                equity = cash + sum(q * (price(x, d, "o") or 0) for x, q in hold.items())
                for sym in want:
                    p = price(sym, d, "o")
                    amt = min(equity / top, cash / (1 + COST_PCT))
                    if p and amt > p:
                        q = int(amt / p)
                        hold[sym] = q
                        cash -= q * p * (1 + COST_PCT)
                        trades += 1
        last_month = month
        curve.append((d, cash + sum(q * (price(x, d) or 0) for x, q in hold.items())))
    return curve, trades


# ------------------------------------------------------------------------------------------------
# Numbers
# ------------------------------------------------------------------------------------------------
def curve_stats(curve):
    v0, v1 = curve[0][1], curve[-1][1]
    years = max(len(curve) / 250, 0.1)
    peak, dd = v0, 0.0
    for _, v in curve:
        peak = max(peak, v)
        dd = max(dd, 1 - v / peak)
    by_year = {}
    for d, v in curve:
        by_year.setdefault(d[:4], [v, v])[1] = v
    prev, yr = v0, {}
    for y in sorted(by_year):
        yr[y] = round(100 * (by_year[y][1] / prev - 1), 1)
        prev = by_year[y][1]
    return {"total_pct": round(100 * (v1 / v0 - 1), 1), "per_year_pct": round(100 * ((v1 / v0) ** (1 / years) - 1), 1),
            "max_drop_pct": round(100 * dd, 1), "years": yr}


def trade_stats(trades):
    r = [t["ret"] for t in trades]
    if not r:
        return {"trades": 0}
    wins, losses = [x for x in r if x > 0], [x for x in r if x <= 0]
    return {"trades": len(r), "win_pct": round(100 * len(wins) / len(r)), "avg_pct": round(100 * statistics.fmean(r), 2),
            "avg_win_pct": round(100 * statistics.fmean(wins), 2) if wins else None,
            "avg_loss_pct": round(100 * statistics.fmean(losses), 2) if losses else None,
            "profit_factor": round(sum(wins) / -sum(losses), 2) if losses and sum(losses) < 0 else None}


def by_rule(trades):
    out = {}
    for t in trades:
        out.setdefault(t["rule"], []).append(t)
    return {k: trade_stats(v) for k, v in sorted(out.items())}


# ------------------------------------------------------------------------------------------------
def run_universe(name, S, nifty, start_day):
    days = [d for d in nifty.d if d >= start_day]
    n200 = {nifty.d[i]: bool(nifty.e200[i] and nifty.c[i] > nifty.e200[i]) for i in range(len(nifty.d))}
    n50 = {nifty.d[i]: bool(nifty.e50[i] and nifty.c[i] > nifty.e50[i]) for i in range(len(nifty.d))}
    liq = name != "Watchlist"                               # the watchlist is traded as it is
    res = {"stocks": len(S), "from": days[0], "to": days[-1],
           "nifty": curve_stats([(d, nifty.c[nifty.idx[d]]) for d in days]), "rows": []}

    def starts(s):
        return next((i for i, d in enumerate(s.d) if d >= start_day), len(s.d))

    def swing(label, **kw):
        allt = [t for s in S.values() for t in swing_trades(s, starts(s), liquid_only=liq, **kw)]
        taken, curve = slot_account(allt, days)
        res["rows"].append({"name": label, "every_signal": trade_stats(allt), "rules": by_rule(allt),
                            "account": {**curve_stats(curve), **trade_stats(taken)}})
        log(f"  {name}: {label}: {len(allt)} signals")

    swing("Current rules (R1+R2+R3)")
    swing("R1 reversal only", rules=("R1",))
    swing("R2 breakout only", rules=("R2",))
    swing("R3 trend only", rules=("R3",))
    swing("R1 + R3 (no breakouts)", rules=("R1", "R3"))
    swing("Current, buys only when NIFTY > 50-day EMA", ok=lambda d: n50.get(d, False))
    swing("Current, buys only when NIFTY > 200-day EMA", ok=lambda d: n200.get(d, False))
    swing("Current, 40-session holding limit", max_hold=40)

    allt = [t for s in S.values() for t in pullback_trades(s, starts(s), liquid_only=liq)]
    taken, curve = slot_account(allt, days)
    res["rows"].append({"name": "Pullback buyer", "every_signal": trade_stats(allt), "rules": {},
                        "account": {**curve_stats(curve), **trade_stats(taken)}})
    log(f"  {name}: pullback: {len(allt)} signals")

    for label, flt in (("Momentum rotation (cash when NIFTY < 200-day EMA)", lambda d: n200.get(d, False)),
                       ("Momentum rotation (always invested)", lambda d: True)):
        curve, ntr = momentum_account(S, days, flt)
        res["rows"].append({"name": label, "every_signal": {"trades": ntr}, "rules": {},
                            "account": {**curve_stats(curve), "trades": ntr}})
        log(f"  {name}: {label}: {ntr} orders")
    return res


def report(results, note):
    L = ["# Paper Trader backtest", "", f"Run {stamp()[:16].replace('T', ' ')} IST. {note}", "",
         "Each strategy runs as a Rs 1 lakh account with 10 equal slots, buying at the next open after a signal, "
         f"with {100 * COST_PCT:.2f}% charges a side. \"Every signal\" is the average result if every signal were taken "
         "(like Ultron). The stock lists are today's lists, which flatters all results; compare rows with each "
         "other and with NIFTY rather than reading any number as a forecast.", ""]
    for name, r in results.items():
        ny = r["nifty"]
        L += [f"## {name} ({r['stocks']} stocks, {r['from']} to {r['to']})", "",
              f"NIFTY 50 over the same days: {ny['total_pct']:+.1f}% ({ny['per_year_pct']:+.1f}% a year), "
              f"biggest drop {ny['max_drop_pct']:.1f}%. By year: " + ", ".join(f"{y} {v:+.1f}%" for y, v in ny["years"].items()), "",
              "| Strategy | Account return | A year | Biggest drop | Trades | Win rate | Every signal: avg / trade | Profit factor |",
              "|---|---|---|---|---|---|---|---|"]
        for row in r["rows"]:
            a, e = row["account"], row["every_signal"]
            L.append(f"| {row['name']} | {a['total_pct']:+.1f}% | {a['per_year_pct']:+.1f}% | {a['max_drop_pct']:.1f}% | "
                     f"{a.get('trades', '')} | {str(a.get('win_pct', '')) + '%' if a.get('win_pct') is not None else ''} | "
                     f"{(str(e['avg_pct']) + '% on ' + str(e['trades'])) if e.get('avg_pct') is not None else ''} | "
                     f"{e.get('profit_factor') or ''} |")
        L += ["", "By year (account return):", "", "| Strategy | " + " | ".join(ny["years"]) + " |",
              "|---|" + "---|" * len(ny["years"])]
        for row in r["rows"]:
            L.append(f"| {row['name']} | " + " | ".join(f"{row['account']['years'].get(y, 0):+.1f}%" for y in ny["years"]) + " |")
        L.append("| NIFTY 50 | " + " | ".join(f"{v:+.1f}%" for v in ny["years"].values()) + " |")
        cur = r["rows"][0]["rules"]
        if cur:
            L += ["", "Current rules, every signal, by rule: " + "; ".join(
                f"**{k}** {v['avg_pct']:+.2f}% a trade, {v['win_pct']}% wins, {v['trades']} trades" for k, v in cur.items()), ""]
    L += ["", "Paper test on past prices only. Not investment advice."]
    return "\n".join(L) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--local", action="store_true", help="use only the candles saved in docs/data/bars")
    ap.add_argument("--range", default="5y")
    a = ap.parse_args(argv)
    wl = [s for s in nf.load_watchlist(WATCHLIST_CSV, set(), include_inactive=False) if s.type == "stock"]
    results = {}
    if a.local:
        from .run import file_key
        nifty = Series("NIFTY", load(BARS / "index-NIFTY_50.json", {})["bars"])
        S = {s.symbol: Series(s.symbol, b) for s in wl if len(b := load(BARS / f"{file_key(s.symbol)}.json", {}).get("bars") or []) >= 100}
        results["Watchlist"] = run_universe("Watchlist", S, nifty, nifty.d[70])
        note = "Quick check on the saved candles only."
    else:
        n500 = nifty500()
        tick = {s.yahoo: s.symbol for s in wl}
        tick.update({sym + ".NS": sym for sym, _, _ in n500 if sym not in tick.values()})
        log(f"Downloading {a.range} of daily candles for {len(tick)} stocks")
        data = download(["^NSEI"] + list(tick), a.range)
        if "^NSEI" not in data:
            sys.exit("NIFTY candles not available")
        nifty = Series("NIFTY", data.pop("^NSEI"))
        S = {tick[t]: Series(tick[t], b) for t, b in data.items()}
        log(f"{len(S)} of {len(tick)} stocks loaded; NIFTY {nifty.d[0]} to {nifty.d[-1]}")
        start = nifty.d[min(260, len(nifty.d) - 1)]        # the first year only warms up the averages
        wl_syms = {s.symbol for s in wl}
        results["Watchlist"] = run_universe("Watchlist", {k: v for k, v in S.items() if k in wl_syms}, nifty, start)
        if n500:
            n5 = {sym for sym, _, _ in n500}
            results["NIFTY 500, liquid stocks only"] = run_universe("NIFTY 500", {k: v for k, v in S.items() if k in n5}, nifty, start)
        note = (f"{a.range} of Yahoo daily candles; the first year only warms up the averages. NIFTY 500 stocks count only "
                f"on days when they traded Rs {MIN_TURNOVER / 1e7:.0f} crore or more a day (20-session average) and closed at Rs {MIN_PRICE:.0f} or more.")
    OUT.mkdir(parents=True, exist_ok=True)
    save(OUT / "report.json", {"generated": stamp(), "note": note, "results": results})
    (OUT / "report.md").write_text(report(results, note), encoding="utf-8")
    log(f"Report written to {OUT / 'report.md'}")


if __name__ == "__main__":
    sys.exit(main())
