"""Self-study: which stocks moved, what was true just before, and what usually came next (docs/data/study.json).

The review (engine/review.py) looks back at the bots' own trades. This part looks at the whole stock list:

  Lists     gainers, losers, new 52-week highs and new 52-week lows over a day, a week, a month and a year,
            for the whole list and for the NIFTY 50.
  Why       for the top movers: the setups that were true at the close BEFORE the move, what happened during it
            (volume, a gap, the sector, insider/fund/broker calls, the best matching headline), whether a bot
            had the stock and, if not, which rule kept it out. A headline is a likely reason, not a proof.
  Patterns  week by week since the trial began: how often each setup came before a big gain AND how often the
            same setup appeared and the stock did not rise. Looking only at the winners would make any setup
            look good.
  Past      the same questions on 5 years of candles (python -m engine.study --past, saved in study_past.json):
            do new highs go on to higher highs, do fallen stocks recover, and which setups paid.

It only reads. A suggestion is something to test; it never changes a rule or places an order.
"""
import argparse
import datetime as dt
import re
import statistics
import sys
import time

from . import news_finder as nf
from . import universe
from .backtest import Series
from .config import BENCHMARK, BOT_TRADE_AMOUNT, COST_PCT, DATA, MARKET_FILTER_EMA
from .indicators import ema
from .signals import _divergence
from .util import load, now, parse, r2, save, stamp

FILE = DATA / "study.json"
PAST_FILE = DATA / "study_past.json"
TRIAL_START = "2026-12-14"
WIDENED = "2026-12-21"                    # first close at which the bots scanned the NIFTY 500, not only the watchlist
MIN_TURNOVER = 5e7                        # Rs 5 crore a day: leaves out stocks a few orders can move
TOP = 15                                  # rows kept per list
EXPLAIN = 10                              # rows per list that get a "why"
YEAR = 250                                # sessions in 52 weeks
JUMP = 0.35                               # a one-day move this big is a split or demerger in the candles, not a gain
BIG = 0.05                                # "a big week": 5% or more
KEEP_WEEKS = 30
KEEP_DAYS = 30
NEWS_SECONDS = 150                        # at most this long on headlines in one run
MIN_BLOCKS = 5                            # a rule must have kept out this many big gainers before it is worth a line

SETUPS = {
    "R1": "Reversal signal (R1)", "R2": "Breakout signal (R2)", "R3": "Trend signal (R3)",
    "high52": "New 52-week high", "near_high": "Within 3% of its 52-week high", "low52": "New 52-week low",
    "vol_up": "Rose on 2x volume", "vol_down": "Fell on 2x volume", "quiet": "Quiet: 20 days inside an 8% range",
    "uptrend": "Uptrend (above the 50- and 200-day EMA)", "downtrend": "Downtrend (below the 200-day EMA)",
    "hot": "Overheated (RSI 70 or more)", "cold": "Oversold (RSI 30 or less)",
    "ran": "Already up 15% in 20 sessions", "fell": "Down 15% in 20 sessions",
    "sector": "Strong sector", "sector_weak": "Weak sector",
    "insider_buy": "Insider buying", "fund_buy": "Fund buying", "upgrade": "Broker upgrade",
}
# Buys that one rule of the bots refuses: what if that rule were loosened?
LOOSER = {
    "vol": "Breakout without 1.5x volume", "hot80": "Breakout with RSI 80 or more",
    "trend": "Breakout while the 20-day EMA is below the 50-day", "macd200": "MACD cross while below the 200-day EMA",
}
BLOCKS = {
    "vol": "Volume was too low for a breakout signal", "hot80": "RSI was 80 or more",
    "trend": "The 20-day EMA was still below the 50-day", "macd200": "MACD crossed up, but below the 200-day EMA",
    "none": "No signal: it had not broken out before the move", "late": "The signal came only with the jump itself",
    "thin": "Too thinly traded for the bots", "new": "Too few candles yet", "market": "The market filter was off",
    "news": "Red-flag news blocked the buy", "price": "One share costs more than Jarvis's buy",
    "before": "The signal came before the bots covered this stock", "slots": "There was a signal, but no bot bought it",
}
EVENTS = {
    "high52": "New 52-week high", "low52": "New 52-week low",
    "gain_day": "Top 10 gainer of the day", "lose_day": "Top 10 loser of the day",
    "gain_week": "Top 10 gainer of the week", "lose_week": "Top 10 loser of the week",
    "gain_month": "Top 10 gainer of the month", "lose_month": "Top 10 loser of the month",
    "gain_year": "Top 10 gainer of the year", "lose_year": "Top 10 loser of the year",
}
SPANS = {"day": 1, "week": 5, "month": 21, "year": YEAR}


# ------------------------------------------------------------------------------------------------
# What is true on one candle
# ------------------------------------------------------------------------------------------------
class Candles(Series):
    def __init__(self, sym, bars):
        super().__init__(sym, bars)
        c = self.c
        self.jumps = [k for k in range(1, len(c)) if abs(c[k] / c[k - 1] - 1) > JUMP]

    def clean(self, a, b):
        """No split-like jump between candle a (not counted) and candle b."""
        return not any(a < k <= b for k in self.jumps)

    def at_high(self, i):
        return i >= YEAR and self.h[i] >= max(self.h[max(0, i - YEAR):i]) and self.clean(max(0, i - YEAR), i)

    def at_low(self, i):
        return i >= YEAR and self.l[i] <= min(self.l[max(0, i - YEAR):i]) and self.clean(max(0, i - YEAR), i)

    def breakout_fails(self, i):
        """Which parts of the breakout rule (R2) fail on candle i. None when there are too few candles."""
        if i < 69 or self.e50[i] is None or self.rsi[i] is None:
            return None
        out = []
        if self.c[i] <= max(self.c[i - 55:i]):
            out.append("high")
        if not self.volx[i] or self.volx[i] < 1.5:
            out.append("vol")
        if self.e20[i] <= self.e50[i]:
            out.append("trend")
        if self.rsi[i] >= 80:
            out.append("hot80")
        return out

    def looser(self, i):
        """Buys on candle i that exactly one rule refused."""
        f = self.breakout_fails(i)
        out = [f[0]] if f and len(f) == 1 and f[0] != "high" else []
        if i >= 200 and self.hist[i] is not None and self.hist[i - 1] is not None and self.e200[i] \
                and self.hist[i - 1] < 0 <= self.hist[i] and self.c[i] < self.e200[i]:
            out.append("macd200")
        return out

    def setups(self, i):
        out = list(self.rules(i))
        c, e50, e200, r, vx = self.c, self.e50[i], self.e200[i], self.rsi[i], self.volx[i]
        if self.at_high(i):
            out.append("high52")
        elif i >= YEAR and c[i] >= 0.97 * max(self.h[max(0, i - YEAR):i + 1]):
            out.append("near_high")
        if self.at_low(i):
            out.append("low52")
        if vx and vx >= 2 and i:
            out.append("vol_up" if c[i] > c[i - 1] else "vol_down")
        if i >= 20:
            if (max(self.h[i - 19:i + 1]) - min(self.l[i - 19:i + 1])) / c[i] <= 0.08:
                out.append("quiet")
            run = c[i] / c[i - 20] - 1
            if run >= 0.15:
                out.append("ran")
            elif run <= -0.15:
                out.append("fell")
        if e200:
            if c[i] > e50 > e200:
                out.append("uptrend")
            elif c[i] < e200:
                out.append("downtrend")
        if r is not None and r >= 70:
            out.append("hot")
        elif r is not None and r <= 30:
            out.append("cold")
        return out


def sector_edge(S, sector, day_index, back):
    """{sector: its average move minus the average move of all stocks}, over `back` candles up to day_index[sym]."""
    by, every = {}, []
    for sym, i in day_index.items():
        s = S[sym]
        if i - back < 0 or not s.clean(i - back, i):
            continue
        m = s.c[i] / s.c[i - back] - 1
        every.append(m)
        if sector.get(sym):
            by.setdefault(sector[sym], []).append(m)
    if not every:
        return {}
    avg = sum(every) / len(every)
    return {k: sum(v) / len(v) - avg for k, v in by.items() if len(v) >= 4}


def with_sector(tags, edge):
    if edge is not None and edge >= 0.03:
        return tags + ["sector"]
    if edge is not None and edge <= -0.03:
        return tags + ["sector_weak"]
    return tags


# ------------------------------------------------------------------------------------------------
# The past: what came next
# ------------------------------------------------------------------------------------------------
class Tally:
    """Returns after an event, against the average stock of the list over the same sessions."""

    def __init__(self):
        self.n, self.ret, self.ex, self.up, self.months, self.years = 0, {}, {}, {}, {}, {}
        self.flags = {}

    def add(self, day, h, ret, avg):
        self.ret.setdefault(h, []).append(ret)
        self.ex.setdefault(h, []).append(ret - avg)
        self.up[h] = self.up.get(h, 0) + (ret > 0)
        self.months.setdefault(h, {}).setdefault(day[:7], []).append(ret - avg)
        if h == 20:
            self.years.setdefault(day[:4], []).append(ret - avg)

    def flag(self, name, yes):
        a = self.flags.setdefault(name, [0, 0])
        a[0] += bool(yes)
        a[1] += 1

    def out(self):
        res = {"n": self.n}
        for h in sorted(self.ret):
            v, x = self.ret[h], self.ex[h]
            m = [sum(q) / len(q) for q in self.months[h].values()]
            t = statistics.mean(m) / (statistics.stdev(m) / len(m) ** .5) if len(m) > 5 and statistics.stdev(m) else None
            if t is not None and h > 21:                    # long windows overlap from month to month: fewer independent months
                t /= (h / 21) ** .5
            res[f"d{h}"] = {"n": len(v), "ret": r2(100 * sum(v) / len(v)), "ex": r2(100 * sum(x) / len(x)),
                            "up": round(100 * self.up[h] / len(v)), "beat": round(100 * sum(q > 0 for q in x) / len(x)),
                            "t": None if t is None else round(t, 1)}
        res["years"] = {y: r2(100 * sum(v) / len(v)) for y, v in sorted(self.years.items()) if len(v) >= 30}
        res["then"] = {k: {"pct": round(100 * a / n), "n": n} for k, (a, n) in self.flags.items() if n}
        return res


def measure(S, sector, cal, start, horizons=(5, 20, 60), log=None):
    """Every setup, loosened rule and list on every session from `start`, and the returns that followed.
    Bought at the next session's open; only stocks that passed the bots' liquidity test that day."""
    first = next((k for k, d in enumerate(cal) if d >= start), len(cal))
    setups, looser, events = {}, {}, {}
    base = Tally()
    big = {}                                                # setup -> [times, rose 5%+ in 5 sessions, fell 5%+]
    recent = {}                                             # (event, symbol) -> calendar index it was last seen
    for k in range(first, len(cal)):
        day = cal[k]
        here = {sym: s.idx[day] for sym, s in S.items() if day in s.idx}
        here = {sym: i for sym, i in here.items() if S[sym].liquid(i)}
        if len(here) < 20:
            continue
        fwd = {}
        for sym, i in here.items():
            s = S[sym]
            for h in horizons:
                if i + h < len(s.c) and s.clean(i, i + h):
                    fwd[sym, h] = s.c[i + h] / s.o[i + 1] - 1
        avg = {}
        for h in horizons:
            v = [fwd[sym, h] for sym in here if (sym, h) in fwd]
            if len(v) >= 20:
                avg[h] = sum(v) / len(v)

        def put(t, sym):
            t.n += 1
            for h in avg:
                if (sym, h) in fwd:
                    t.add(day, h, fwd[sym, h], avg[h])
        edge = sector_edge(S, sector, here, 20)
        found = {}
        for sym, i in here.items():
            s = S[sym]
            tags = with_sector(s.setups(i), edge.get(sector.get(sym)))
            found[sym] = tags
            put(base, sym)
            s_ = S[sym]
            if k % 5 == 0 and i + 20 < len(s_.c) and s_.clean(i, i + 20):   # how often any stock moves 5%, for comparison
                base.flag("plus5_20", max(s_.h[i + 1:i + 21]) >= 1.05 * s_.c[i])
                base.flag("minus5_20", min(s_.l[i + 1:i + 21]) <= 0.95 * s_.c[i])
            for tag in tags:
                put(setups.setdefault(tag, Tally()), sym)
            for tag in s.looser(i):
                put(looser.setdefault(tag, Tally()), sym)
            f = fwd.get((sym, 5))
            if f is not None:
                for tag in tags + ["base"]:
                    b = big.setdefault(tag, [0, 0, 0])
                    b[0] += 1
                    b[1] += f >= BIG
                    b[2] += f <= -BIG
        lists = {"high52": [x for x in here if "high52" in found[x]], "low52": [x for x in here if "low52" in found[x]]}
        for name, back in SPANS.items():
            m = sorted((S[x].c[i] / S[x].c[i - back] - 1, x) for x, i in here.items() if i >= back and S[x].clean(i - back, i))
            if len(m) >= 50:
                lists["gain_" + name] = [x for v, x in m[-10:] if v > 0]
                lists["lose_" + name] = [x for v, x in m[:10] if v < 0]
        for ev, syms in lists.items():
            gap = 20 if ev.endswith(("month", "year", "52")) else 5
            for sym in syms:
                last = recent.get((ev, sym))
                recent[ev, sym] = k
                if last is not None and k - last <= gap:
                    continue                                # still the same run: count its first day only
                t, s, i = events.setdefault(ev, Tally()), S[sym], here[sym]
                put(t, sym)
                for h in horizons[1:]:
                    if i + h >= len(s.c) or not s.clean(i, i + h):
                        continue
                    hi, lo = max(s.h[i + 1:i + h + 1]), min(s.l[i + 1:i + h + 1])
                    if ev == "high52":
                        t.flag(f"higher{h}", hi > s.h[i])
                        t.flag(f"plus5_{h}", hi >= 1.05 * s.c[i])
                        t.flag(f"minus5_{h}", lo <= 0.95 * s.c[i])
                    elif ev == "low52":
                        t.flag(f"lower{h}", lo < s.l[i])
                        t.flag(f"plus5_{h}", hi >= 1.05 * s.c[i])
                        t.flag(f"minus5_{h}", lo <= 0.95 * s.c[i])
                    else:
                        was = s.c[i - SPANS[ev.split("_")[1]]]
                        # a loser that got back to where it fell from; a gainer that gave the whole gain back
                        t.flag(f"undone{h}", max(s.c[i + 1:i + h + 1]) >= was if ev.startswith("lose") else min(s.c[i + 1:i + h + 1]) <= was)
        if log and (k - first) % 100 == 0:
            log(f"{day}: {len(here)} stocks")
    return {"base": base.out(), "setups": {k: t.out() for k, t in setups.items()}, "looser": {k: t.out() for k, t in looser.items()},
            "events": {k: t.out() for k, t in events.items()},
            "week": {k: {"n": n, "rose": round(100 * a / n, 1), "fell": round(100 * b / n, 1)} for k, (n, a, b) in big.items()}}


def paid(row):
    """Did this pay in the past? 'yes', 'no' or 'unclear', from the 20-session return above the average stock.
    It has to be larger than the charges, unlikely to be luck, and point the same way in nearly every year."""
    d = (row or {}).get("d20")
    if not d or d["n"] < 100 or d["t"] is None or abs(d["ex"]) < 100 * 2 * COST_PCT or abs(d["t"]) < 2:
        return "unclear"
    sign = 1 if d["ex"] > 0 else -1
    if d["t"] * sign < 0 or sum(y * sign < 0 for y in row["years"].values()) > 1:
        return "unclear"
    return "yes" if sign > 0 else "no"


# ------------------------------------------------------------------------------------------------
# Today's lists and the reasons behind them
# ------------------------------------------------------------------------------------------------
def _back(day, name):
    d = dt.date.fromisoformat(day)
    if name == "day":
        return (d - dt.timedelta(days=1)).isoformat()
    if name == "week":
        return (d - dt.timedelta(days=7)).isoformat()
    y, m = (d.year, d.month - 1) if name == "month" else (d.year - 1, d.month)
    if m == 0:
        y, m = y - 1, 12
    for dd in range(d.day, 27, -1):
        try:
            return dt.date(y, m, dd).isoformat()
        except ValueError:
            continue
    return dt.date(y, m, min(d.day, 28)).isoformat()


def _base_index(s, day):
    """The last candle on or before `day`."""
    lo, hi = 0, len(s.d)
    while lo < hi:
        mid = (lo + hi) // 2
        if s.d[mid] <= day:
            lo = mid + 1
        else:
            hi = mid
    return lo - 1


def holdings(accounts, sym, base_day, end):
    """[(bot name, bought on)] for bots that held `sym` at some point after the close of base_day, up to `end`."""
    out = []
    for a in accounts.values():
        opened = None
        spans = []
        for t in a.get("trades") or []:
            if t["symbol"] != sym:
                continue
            if t["side"] == "BUY":
                opened = opened or t["time"][:10]
            elif opened:
                spans.append((opened, t["time"][:10]))
                opened = None
        if opened:
            spans.append((opened, "9999"))
        hit = [x for x in spans if x[0] <= end and x[1] > base_day]
        if hit:
            out.append((a["name"], hit[-1][0]))
    return out


class Context:
    def __init__(self, S, sector, accounts, bench, calls, history, ranks):
        self.S, self.sector, self.accounts, self.calls, self.ranks = S, sector, accounts, calls, ranks
        self.blocked = {(h["date"], h["symbol"]): h["news_block"] for h in history if h.get("news_block")}
        self.covered = {h["symbol"]: h["date"] for h in reversed(history)}
        c = [b[4] for b in bench]
        e = ema(c, MARKET_FILTER_EMA) if MARKET_FILTER_EMA else [None] * len(c)
        self.market_ok = {b[0]: e[k] is None or c[k] > e[k] for k, b in enumerate(bench)}
        self._edge = {}

    def edge(self, day, back):
        if (day, back) not in self._edge:
            here = {x: s.idx[day] for x, s in self.S.items() if day in s.idx}
            self._edge[day, back] = sector_edge(self.S, self.sector, here, back)
        return self._edge[day, back]

    def before(self, sym, i):
        """The setups that were true at the close of candle i."""
        s = self.S[sym]
        tags = with_sector(s.setups(i), self.edge(s.d[i], 20).get(self.sector.get(sym)))
        since = (dt.date.fromisoformat(s.d[i]) - dt.timedelta(days=10)).isoformat()
        for c in self.calls.get(sym, []):
            if c["kind"] in ("insider_buy", "fund_buy", "upgrade") and since <= c["time"][:10] <= s.d[i] and c["kind"] not in tags:
                tags.append(c["kind"])
        return tags

    def kept_out(self, sym, b, i):
        """(tag, sentence): which rule of Jarvis and Ultron kept them out of a move from candle b to candle i."""
        s = self.S[sym]
        if b < 69:
            return "new", "The bots need 70 candles before they can judge a stock."
        if not s.liquid(b):
            return "thin", f"It trades about Rs {(s.turn[b] or 0) / 1e7:.0f} crore a day (the bots want Rs 25 crore) or costs under Rs 50."
        for k in range(b, i):                               # a signal on candle k buys at the open of k + 1
            rules = s.rules(k)
            if not rules:
                continue
            day = s.d[k]
            what = f"{'/'.join(rules)} signal on {day}"
            if (day, sym) in self.blocked:
                return "news", f"{what}, but the news check blocked it: {self.blocked[day, sym]}."
            if not self.market_ok.get(day, True):
                return "market", f"{what}, but NIFTY was below its {MARKET_FILTER_EMA}-day EMA, so no new buys."
            if day < TRIAL_START or (day < WIDENED and self.covered.get(sym, "9999") > day):
                return "before", f"{what}, before the bots were watching this stock."
            if s.c[k] * (1 + COST_PCT) > BOT_TRADE_AMOUNT:
                return "price", f"{what}, but one share costs more than Rs {BOT_TRADE_AMOUNT:,.0f}, Jarvis's whole buy."
            return "slots", f"{what}, but no bot bought it."
        if s.rules(i):
            return "late", f"The {'/'.join(s.rules(i))} signal came only at the close of {s.d[i]}, after the jump. A bot can buy it at the next open."
        best = None
        for k in range(b, i):
            f = s.breakout_fails(k)
            if f is None:
                continue
            if best is None or len(f) < len(best[1]) or (len(f) == len(best[1]) and "high" in best[1] and "high" not in f):
                best = (k, f)
            if "macd200" in s.looser(k) and "high" in f:
                return "macd200", f"MACD crossed up on {s.d[k]}, but the price was below its 200-day EMA, so the trend rule said no."
        if best is None:
            return "new", "Too few candles to judge it."
        k, f = best
        if "high" in f:
            top = max(s.c[k - 55:k])
            return "none", f"It was still {100 * (1 - s.c[k] / top):.1f}% below its 55-day high on {s.d[k]}, so there was no breakout to buy."
        why = {"vol": f"volume was only {s.volx[k] or 0:.1f}x normal (needs 1.5x)", "hot80": f"RSI was {s.rsi[k]:.0f} (must be under 80)",
               "trend": "the 20-day EMA was still below the 50-day"}
        return f[0], f"It broke out on {s.d[k]}, but " + " and ".join(why[x] for x in f) + "."

    def explain(self, sym, b, i, gainer=True):
        s = self.S[sym]
        out = {"before": self.before(sym, b), "during": []}
        k = (max if gainer else min)(range(b + 1, i + 1), key=lambda j: s.c[j] / s.c[j - 1])
        move = 100 * (s.c[k] / s.c[k - 1] - 1)
        vx = s.volx[k]
        text = f"{'Best' if gainer else 'Worst'} day {s.d[k]}: {move:+.1f}%" if i - b > 1 else ""
        if vx and vx >= 1.5:
            text += (" on " if text else "Traded ") + f"{vx:.1f}x normal volume"
        elif vx and i - b == 1:
            text = f"Volume was ordinary ({vx:.1f}x)"
        if text:
            out["during"].append(text + ".")
        gap = 100 * (s.o[k] / s.c[k - 1] - 1)
        if abs(gap) >= 2 and (gap > 0) == gainer:
            out["during"].append(f"It opened {gap:+.1f}% that morning, so most of it came overnight." if abs(gap) >= abs(move) / 2
                                 else f"It opened {gap:+.1f}% that morning.")
        e = self.edge(s.d[i], i - b).get(self.sector.get(sym))
        if e is not None and abs(e) >= 0.01 and (e > 0) == gainer:
            out["during"].append(f"Its whole sector ({self.sector[sym]}) did {'better' if e > 0 else 'worse'} than the market, by {abs(100 * e):.1f} points.")
        for c in self.calls.get(sym, []):
            if s.d[b] < c["time"][:10] <= s.d[i] and c["kind"] != "view":
                out["during"].append(c["text"].rstrip(".") + ".")
                if len(out["during"]) >= 5:
                    break
        had = holdings(self.accounts, sym, s.d[b], s.d[i])
        if had:
            out["had"] = [f"{n} (bought {d})" for n, d in had]
        elif gainer:
            out["tag"], out["missed"] = self.kept_out(sym, b, i)
            if sym in self.ranks:
                out["missed"] += f" Vision ranks it {self.ranks[sym]} by momentum and buys the top 10 once a month."
        return out


CAUSE = [("Results", r"\bq[1-4]\b|quarter(ly)?\b|\bresults\b|net profit|ebitda|\bpat\b|earnings"),
         ("Order win", r"\b(bags?|wins?|secures?|receives?|gets?|new|cr|crore|mn|million)\b.{0,40}\b(orders?|contracts?|deal)\b|\border (book|win)s?\b"),
         ("Broker call", r"\bupgrade|downgrade|target price|price target|brokerage|initiates coverage|\boverweight\b"),
         ("Approval or regulator", r"usfda|\bfda\b|approval|\bsebi\b|\brbi\b|\bcci\b|licen[cs]e|penalty|tax (demand|notice|department)|tariff"),
         ("Deal or stake", r"\bstake\b|acqui|merger|demerger|block deal|bulk deal|joint venture|\bqip\b|open offer|buyback"),
         ("Company payout", r"\b(dividend|bonus issue|stock split)\b"),
         ("Business update", r"guidance|outlook|capacity|new plant|launch|\bceo\b|managing director|capex|cyber")]
CAUSE = [(n, re.compile(p, re.I)) for n, p in CAUSE]
UP = re.compile(r"\b(jump|surge|soar|rall(y|ies)|rise|rising|gain|zoom|climb|rebound|spurt|advance)\w*|\b(new|record|52-week|all-time) high\b|\bup \d", re.I)
DOWN = re.compile(r"\b(fall|fell|drop|tank|slump|slid|crash|plunge|tumble|sink|declin|crack|losing)\w*|\b\d+(\.\d+)?% (down|lower)\b|\b(new|record|52-week) low\b|\bdown \d", re.I)
PRICE = re.compile(r"\b(shares?|stocks?)\b", re.I)
MONEY = re.compile(r"\b(shares?|stocks?|rs|crore|cr|ltd|limited|orders?|results|stake|usfda|target price)\b|₹|\bq[1-4]", re.I)
WIRE = re.compile(r"\b(out|under)performs? (the )?(market|competitors)|trading window|multibagger stocks?\b.*\blist\b|share price history", re.I)   # automatic notes that explain nothing
MIN_MOVE = {"day": 2.0, "week": 4.0}      # below this a move needs no headline


def headline(stock, after, until, up, cache):
    """The headline that best fits a move between two dates, or None. "sure" when it talks about the share price
    moving that way; otherwise it is only something that was in the news then."""
    if stock is None or not stock.search:
        return None
    if stock.symbol not in cache:
        try:
            cache[stock.symbol] = nf.google_news(stock, 8 * 24)
        except Exception:                                   # noqa: BLE001 - no headline is not an error
            cache[stock.symbol] = []
        time.sleep(nf.GOOGLE_DELAY_SECONDS)
    best, right, wrong = None, UP if up else DOWN, DOWN if up else UP
    for it in cache[stock.symbol]:
        title = nf.clean(it.title)
        if not title or not it.published or nf.ROUNDUP.search(title) or WIRE.search(title) or not nf.mentions(title, stock.terms):
            continue
        t = parse(stamp(it.published))
        if not (f"{after}T15:30" <= t.isoformat()[:16] <= f"{until}T23:59"):
            continue
        cause = next((n for n, rx in CAUSE if rx.search(title)), None)
        about_price = bool(PRICE.search(title))
        sure = about_price and bool(right.search(title))
        if about_price and not sure and wrong.search(title):
            continue                                        # it explains a move the other way
        if not sure and not (cause and MONEY.search(title)):
            continue
        if not sure and t.isoformat()[:16] > f"{until}T15:30":
            continue                                        # after the close only a report of the move itself can count
        points = (4 if sure else 0) + (2 if cause else 0) + bool(re.search(r"\b(after|as|on|amid|over|following|why|because|due)\b", title, re.I))
        if best is None or points > best[0]:
            best = (points, {"title": title, "url": it.url, "source": it.source, "time": stamp(t), "cause": cause, "sure": sure})
    return best[1] if best else None


def make_lists(ctx, day, members):
    """Gainers, losers, new highs and new lows of one group of stocks, over each period."""
    S, out = ctx.S, {}
    for name in SPANS:
        since = _back(day, name)
        moves, highs, lows = [], [], []
        for sym in members:
            s = S[sym]
            i = s.idx[day]
            b = _base_index(s, since)
            if b < 0 or b >= i or not s.clean(b, i):
                continue
            row = {"s": sym, "c": s.c[i], "p": r2(100 * (s.c[i] / s.c[b] - 1)), "b": b, "i": i}
            moves.append(row)
            if name == "year":
                continue
            for test, col, bag, pick in ((s.at_high, s.h, highs, max), (s.at_low, s.l, lows, min)):
                hits = [k for k in range(b + 1, i + 1) if test(k)]
                if hits:
                    level = pick(col[k] for k in hits)
                    bag.append({**row, "at": s.d[hits[-1]], "lvl": level, "off": r2(100 * (s.c[i] / level - 1))})
        moves.sort(key=lambda r: -r["p"])
        up, dn = [r for r in moves if r["p"] > 0], [r for r in reversed(moves) if r["p"] < 0]
        out[name] = {"from": since, "up": len(up), "down": len(dn), "gain": up[:TOP], "lose": dn[:TOP]}
        if name != "year":
            out[name].update(highs=len(highs), lows=len(lows), high=sorted(highs, key=lambda r: -r["off"])[:TOP],
                             low=sorted(lows, key=lambda r: r["off"])[:TOP])
    return out


# ------------------------------------------------------------------------------------------------
# Week by week: setups before big gains, and how often they led nowhere
# ------------------------------------------------------------------------------------------------
def week_row(ctx, week_id, monday, day):
    """One week (Friday's close to `day`): the top 10 gainers, their setups, and every stock that had the same setups."""
    S, moves = ctx.S, []
    before_monday = (dt.date.fromisoformat(monday) - dt.timedelta(days=1)).isoformat()
    for sym, s in S.items():
        i, b = _base_index(s, day), _base_index(s, before_monday)
        if b < 20 or i <= b or not s.clean(b, i) or not s.liquid(b):
            continue
        moves.append((s.c[i] / s.c[b] - 1, sym, b, i))
    if len(moves) < 20:
        return None
    moves.sort(reverse=True)
    counts, top = {}, []
    for m, sym, b, i in moves:
        for tag in ctx.before(sym, b):
            q = counts.setdefault(tag, [0, 0, 0])
            q[0] += 1
            q[1] += m >= BIG
            q[2] += m <= -BIG
    for m, sym, b, i in moves[:10]:
        if m <= 0:
            break
        e = ctx.explain(sym, b, i)
        top.append({"s": sym, "p": r2(100 * m), "before": e["before"], "had": e.get("had"), "tag": e.get("tag")})
    return {"id": week_id, "from": monday, "to": day, "stocks": len(moves), "rose": sum(m[0] >= BIG for m in moves),
            "fell": sum(m[0] <= -BIG for m in moves), "top": top, "counts": counts}


def weeks(ctx, old, cal, day):
    done = {w["id"]: w for w in old if w.get("final")}
    spans = {}
    for d in cal:
        if TRIAL_START <= d <= day:
            x = dt.date.fromisoformat(d)
            iso = x.isocalendar()
            w = spans.setdefault(f"{iso[0]}-W{iso[1]:02d}", [(x - dt.timedelta(days=x.weekday())).isoformat(), d])
            w[1] = d
    out = []
    ids = sorted(spans)[-KEEP_WEEKS:]
    for wid in ids:
        monday, last = spans[wid]
        row = done.get(wid) or week_row(ctx, wid, monday, last)
        if row:
            row["final"] = wid != ids[-1]                   # a week is closed once a later one has begun
            out.append(row)
    return out


def patterns(rows, past):
    """Setups before big gains against every time they appeared, and the rules that kept the bots out."""
    top = [t for w in rows for t in w["top"]]
    total = {}
    for w in rows:
        for tag, (n, a, b) in w["counts"].items():
            q = total.setdefault(tag, [0, 0, 0])
            q[0] += n
            q[1] += a
            q[2] += b
    all_n, all_up = sum(w["stocks"] for w in rows), sum(w["rose"] for w in rows)
    ps = past.get("setups") or {}
    setups = [{"key": k, "top": sum(k in t["before"] for t in top), "n": n, "rose": a, "fell": b, "flat": n - a - b,
               "past": (ps.get(k) or {}).get("d20"), "paid": paid(ps.get(k))} for k, (n, a, b) in total.items()]
    setups.sort(key=lambda r: (-r["top"], -r["n"]))
    blocks = {}
    for w in rows:
        for t in w["top"]:
            if t.get("tag"):
                q = blocks.setdefault(t["tag"], [0, set()])
                q[0] += 1
                q[1].add(w["id"])
    pl = past.get("looser") or {}
    out = [{"key": k, "n": n, "weeks": len(ws), "past": (pl.get(k) or {}).get("d20"), "paid": paid(pl.get(k)) if k in LOOSER else None}
           for k, (n, ws) in blocks.items()]
    out.sort(key=lambda r: -r["n"])
    return {"weeks": len(rows), "gainers": len(top), "had": sum(bool(t.get("had")) for t in top),
            "stocks": all_n, "rose": all_up, "setups": setups, "blocks": out}


def lessons(pat, past):
    """Plain sentences. Something to test needs a repeat in the trial and support in the past candles."""
    out = []
    ev = past.get("events") or {}
    say = {"yes": "did better than the average stock", "no": "did worse than the average stock", "unclear": "did about the same as the average stock"}
    for key, what in (("high52", "stocks at a new 52-week high"), ("low52", "stocks at a new 52-week low"),
                      ("gain_month", "the month's top gainers"), ("lose_month", "the month's top losers")):
        e = ev.get(key)
        if e and e.get("d20"):
            v = paid(e)
            recent = [f"{y} {x:+.1f}" for y, x in list(e["years"].items())[-2:]]
            out.append({"k": "past", "t": f"Past 4 years: {what} {say[v]} over the next 20 sessions ({e['d20']['ex']:+.1f} points, {e['n']:,} cases"
                                            + (f"; {', '.join(recent)}" if v != "unclear" else "") + ")."})
    span = f"{(past.get('from') or '')[:4]}-{(past.get('to') or '')[:4]}"
    if pat["gainers"]:
        out.append({"k": "info", "t": f"The bots held {pat['had']} of the {pat['gainers']} biggest weekly gainers since the trial began (weeks so far: {pat['weeks']})."})
    for b in pat["blocks"]:
        if b["key"] not in LOOSER or b["n"] < MIN_BLOCKS or b["weeks"] < 2:
            continue
        p = b["past"] or {}
        fact = f"{BLOCKS[b['key']]}: this kept the bots out of {b['n']} big weekly gainers."
        if b["paid"] == "yes":
            out.append({"k": "test", "t": f"{fact} In {span}, buying them anyway ({p['n']} times) beat the average stock by {p['ex']:+.1f} points in 20 sessions. Worth a proper backtest."})
        else:
            out.append({"k": "keep", "t": f"{fact} But in {span} buying them anyway ({p.get('n', 0)} times) made {p.get('ex', 0):+.1f} points against the average stock, which is not a clear gain. Keep the rule."})
    if not any(x["k"] in ("test", "keep") for x in out):
        out.append({"k": "info", "t": f"No rule has kept the bots out of {MIN_BLOCKS} or more big weekly gainers over at least 2 weeks yet, so there is nothing to test so far."})
    return out


# ------------------------------------------------------------------------------------------------
# Build
# ------------------------------------------------------------------------------------------------
def sectors():
    return {r["symbol"]: r.get("industry") for r in (load(universe.FILE, {}).get("stocks") or []) if r.get("industry")}


def build(accounts, day, stocks, bars_by_sym, bench, calls=(), history=(), ranks=None, news=True):
    """Write study.json for the session `day`. `ranks`: {symbol: Vision's momentum rank}."""
    by = {s.symbol: s for s in stocks if s.type == "stock"}
    S = {x: Candles(x, bars_by_sym[x]) for x in by if len(bars_by_sym.get(x) or []) >= 30}
    call_map = {}
    for c in calls:
        call_map.setdefault(c["symbol"], []).append(c)
    ctx = Context(S, sectors(), accounts, bench, call_map, list(history), ranks or {})
    here = [x for x, s in S.items() if day in s.idx and (s.turn[s.idx[day]] or 0) >= MIN_TURNOVER]
    n50 = universe.nifty50()
    groups = {"all": make_lists(ctx, day, here)}
    if n50:
        groups["n50"] = make_lists(ctx, day, [x for x, s in S.items() if day in s.idx and (by[x].nse_symbol or x) in n50])
    why, want = {}, []
    for g in groups.values():
        for name in ("day", "week", "month"):
            for side in ("gain", "lose"):
                for r in g[name][side][:EXPLAIN]:
                    key = f"{name}:{r['s']}"
                    if key not in why:
                        why[key] = ctx.explain(r["s"], r["b"], r["i"], side == "gain")
                        if abs(r["p"]) >= MIN_MOVE.get(name, 999):
                            want.append((name != "day", key, r["s"], S[r["s"]].d[r["b"]], side == "gain"))
    if news:
        cache, t0 = {}, time.time()
        for _, key, sym, after, up in sorted(want, key=lambda w: w[0]):         # today's movers first
            if sym not in cache and time.time() - t0 > NEWS_SECONDS:
                continue
            h = headline(by[sym], after, day, up, cache)
            if h:
                why[key]["news"] = h
    for g in groups.values():
        for p in g.values():
            for side in ("gain", "lose", "high", "low"):
                for r in p.get(side) or []:
                    r.pop("b"), r.pop("i")
    past = load(PAST_FILE, {})
    old = load(FILE, {})
    d = groups["all"]["day"]                                # a short diary, so earlier days can be looked up
    diary = {"date": day, "up": d["up"], "down": d["down"], "highs": d["highs"], "lows": d["lows"], "gain": [], "lose": []}
    for side in ("gain", "lose"):
        for r in d[side][:5]:
            w = why.get(f"day:{r['s']}") or {}
            diary[side].append({"s": r["s"], "p": r["p"], "before": w.get("before") or [], "had": w.get("had"), "tag": w.get("tag"),
                                "news": (w.get("news") or {}).get("title") if (w.get("news") or {}).get("sure") else None})
    days = sorted([x for x in old.get("days") or [] if x["date"] != day] + [diary], key=lambda x: x["date"], reverse=True)[:KEEP_DAYS]
    rows = weeks(ctx, old.get("weeks") or [], [b[0] for b in bench], day)
    pat = patterns(rows, past)
    out = {"updated": stamp(), "date": day, "stocks": len(here), "labels": {"setups": SETUPS, "blocks": BLOCKS},
           "names": {x: short(by[x]) for x in {r["s"] for g in groups.values() for p in g.values()
                                               for k in ("gain", "lose", "high", "low") for r in p.get(k) or []}},
           "lists": groups, "why": why, "days": days, "weeks": rows, "patterns": pat, "lessons": lessons(pat, past)}
    save(FILE, out)
    return out


def short(stock):
    m = re.search(r'"([^"]+)"', stock.search or "")
    return m.group(1) if m else stock.symbol


# ------------------------------------------------------------------------------------------------
# Command line: the 5-year study, and a preview of study.json that touches nothing else
# ------------------------------------------------------------------------------------------------
def run_past(rng="5y"):
    from .prices import many
    from .run import load_watchlist
    universe.refresh()
    watch = load_watchlist()
    stocks = [s for s in watch + universe.extra_stocks(watch) if s.type == "stock"]
    data, errors = many([s.yahoo for s in stocks] + [BENCHMARK], rng, workers=6)
    cal = [b[0] for b in data[BENCHMARK]["bars"]]
    last = now().date().isoformat()
    cal = [d for d in cal if d < last]                      # today's candle may not be final
    S = {s.symbol: Candles(s.symbol, [b for b in data[s.yahoo]["bars"] if b[0] < last]) for s in stocks
         if s.yahoo in data and len(data[s.yahoo]["bars"]) >= 260}
    print(f"{len(S)} stocks, {len(errors)} without prices", flush=True)
    start = cal[YEAR + 5]
    res = measure(S, sectors(), cal, start, log=lambda m: print(m, flush=True))
    save(PAST_FILE, {"updated": stamp(), "from": start, "to": cal[-1], "stocks": len(S), "labels": {"setups": SETUPS, "looser": LOOSER, "events": EVENTS},
                     **res, "verdicts": {k: paid(v) for k, v in res["events"].items()}})


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--past", action="store_true", help="measure 5 years of candles and write study_past.json")
    ap.add_argument("--preview", action="store_true", help="write study.json from fresh prices, without touching the bots")
    a = ap.parse_args(argv)
    if a.past:
        run_past()
    if a.preview:
        from . import run
        run.build_study(print)


if __name__ == "__main__":
    sys.exit(main())
