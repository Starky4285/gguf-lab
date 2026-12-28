"""Past-data test of the redesigned bot line-up (22 Dec 2026). Test only: no bot reads this file.

    python -m engine.lineup_data candles.json.gz 10y      (needs Yahoo: GitHub Actions)
    python -m engine.lineup_bt candles.json.gz out.json.gz watchlist|nifty500|live [replays] [workers] [lineup|ceiling]

One account is replayed day by day with the live engine's fills: a signal on a finished candle buys at the next
open; a stop sells at the stop, or at the open when the day opens below it; other exits sell at the next open;
COST_PCT a side; whole shares only; the account is valued at every close.

The new rules were fixed before the first run, and the settings around them are only varied to see whether a
result depends on one exact number. The rules' indicators come from engine/backtest.py (same as the live signals).
"""
import gzip
import json
import random
import statistics
import sys
from concurrent.futures import ProcessPoolExecutor

from .backtest import Series, curve_stats, momentum_account, trade_stats
from .config import COST_PCT

CAPITAL = 100_000.0
PERIODS = {"last4": ("2023-01-04", "9999"), "before": ("2018-01-01", "2022-12-31")}
RULE_ORDER = {"R1": 0, "R2": 1, "R3": 2, "PB": 3}

JARVIS_NOW = dict(rules=("R1", "R2", "R3"), order="rule", market=50, size="flat", slots=10, stop=2.0,
                  ema_exit=True, max_hold=20, trail=None, dud=None, bounce=False, chase=False, sector=None, strong=False)
DESIGN = dict(JARVIS_NOW, order="strength", size="risk", ema_exit=False, max_hold=None, trail=3.0, dud=20, chase=True, sector=3)
ULTRON_NEW = dict(DESIGN, rules=("R2",))
JARVIS_NEW = dict(DESIGN, rules=("PB",), strong=True, chase=False)       # a dip is by definition not a chase
JARVIS_NEW_BOUNCE = dict(JARVIS_NEW, trail=None, dud=None, bounce=True, max_hold=10, stop=3.0)

W = {}                                                   # per-process data


REAL_CRASH = {"YESBANK", "RPOWER", "SAMMAANCAP", "INDUSINDBK"}       # big falls that really happened


def clean(sym, bars):
    """Undo price breaks that are not trading: a candle far off that reverses at once is dropped; a split, bonus
    or demerger Yahoo has not adjusted (a fall of a third or more overnight) rescales the candles before it."""
    out = []
    for k, b in enumerate(bars):
        if 0 < k < len(bars) - 1 and abs(b[4] / bars[k - 1][4] - 1) > 0.6 and abs(bars[k + 1][4] / bars[k - 1][4] - 1) < 0.2:
            continue
        out.append(list(b))
    if sym in REAL_CRASH:
        return out
    raw, f = [tuple(b) for b in out], 1.0
    for k in range(len(out) - 1, 0, -1):
        gap = raw[k][1] / raw[k - 1][4]
        if gap < 0.7 and raw[k][4] / raw[k - 1][4] < 0.7:
            f *= gap
        if f != 1.0:
            out[k - 1][1:5] = [x * f for x in out[k - 1][1:5]]
            out[k - 1][5] = out[k - 1][5] / f
    return out


def prepare(sym_bars):
    """Every buy signal of one stock with what the account needs to know about that candle."""
    sym, bars = sym_bars
    s = Series(sym, bars)
    s.sig = {}
    for i in range(205, len(s.c)):
        rs = s.rules(i)
        if s.e200[i] and s.c[i] > s.e200[i] and s.rsi2[i] is not None and s.rsi2[i] < 10:
            rs = rs + ["PB"]
        if rs and s.atr[i]:
            s.sig[s.d[i]] = (rs, i)
    return s


def init(path, universe):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        doc = json.load(f)
    W["N"] = N = Series("NIFTY", doc["nifty"])
    wl = set(doc["watchlist"])
    names = [x for x in doc["bars"] if universe == "live" or (x in wl if universe == "watchlist" else x in doc["sector"])]
    W["S"] = {x: prepare((x, clean(x, doc["bars"][x]))) for x in names}
    W["sector"], W["liq"] = doc["sector"], universe != "watchlist"
    W["always"] = wl if universe == "live" else set()    # the live bots trade watchlist stocks whatever their turnover
    W["by_day"] = by = {}
    for x, s in W["S"].items():
        for d, (rs, i) in s.sig.items():
            by.setdefault(d, []).append((x, rs, i))
    W["mkt"] = {p: {d: bool(N.c[i] > (e[i] or 9e9)) for i, d in enumerate(N.d)} for p, e in ((50, N.e50), (200, N.e200))}


def candidates(d, cfg, rnd):
    out, N = [], W["N"]
    if cfg["market"] and not W["mkt"][cfg["market"]].get(d):
        return out
    ni = N.idx[d]
    for x, rs, i in W["by_day"].get(d, ()):
        rs = [r for r in rs if r in cfg["rules"]]
        s = W["S"][x]
        if not rs or (W["liq"] and x not in W["always"] and not s.liquid(i)) or (cfg.get("miss") and rnd.random() < cfg["miss"]):
            continue
        if cfg["chase"] and (s.rsi[i] > cfg.get("max_rsi", 70) or s.c[i] > (1 + cfg.get("max_gap", 0.06)) * s.e20[i]):
            continue
        strength = s.c[i] / s.c[i - 126] - N.c[ni] / N.c[ni - 126] if ni >= 126 else 0
        if cfg["strong"] and strength <= 0:
            continue
        if cfg.get("max_jump") and s.c[i] / s.c[i - 1] - 1 >= cfg["max_jump"]:
            continue                                     # the signal day itself was already a very big jump
        rule = min(rs, key=RULE_ORDER.get)
        key = {"rule": (RULE_ORDER[rule], -(s.volx[i] or 0)), "strength": (-strength,), "random": (rnd.random(),)}[cfg["order"]]
        out.append((key, x, rule, s.atr[i], s.c[i]))
    out.sort()
    return out


def account(cfg, period, seed=0, unlimited=False):
    S, N, rnd = W["S"], W["N"], random.Random(seed)
    a, b = PERIODS[period]
    cost = cfg.get("cost", COST_PCT)
    days = [d for d in N.d if a <= d <= b]
    prev = N.d[N.idx[days[0]] - 1]
    cash, pos, trades, curve, held, invested = CAPITAL, {}, [], [], {}, 0.0
    sells, buys, equity = {}, candidates(prev, cfg, rnd), CAPITAL

    def close(x, px, d, why):
        nonlocal cash
        p = pos.pop(x)
        cash += p["q"] * px * (1 - cost)
        r = px * (1 - cost) / (p["in"] * (1 + cost)) - 1
        i0, i1 = N.idx[p["d"]], N.idx[d]
        trades.append({"sym": x, "rule": p["rule"], "in": p["d"], "out": d, "ret": r, "why": why, "days": i1 - i0, "gap": p["gap"],
                       "mkt": N.c[i1] / N.o[i0] - 1, "pnl": p["q"] * (px * (1 - cost) - p["in"] * (1 + cost))})

    for d in days:
        for x in list(sells):
            i = S[x].idx.get(d)
            if i is not None:                            # no candle today: it sells on the next one
                close(x, S[x].o[i], d, sells.pop(x))
        for _, x, rule, atr, sig_close in buys:
            s = S[x]
            i = s.idx.get(d)
            if x in pos or i is None or (not unlimited and len(pos) >= cfg["slots"]):
                continue
            if cfg["sector"] and not unlimited:
                sec = W["sector"].get(x)
                if sec and sum(W["sector"].get(y) == sec for y in pos) >= cfg["sector"]:
                    continue
            o = s.o[i]
            first = o / sig_close - 1                    # how far the open is from the close the signal was made on
            if cfg.get("floor") is not None and first < -cfg["floor"]:
                continue                                 # opened well below the signal's close: the move is already failing
            ceiling = cfg.get("ceiling")                 # a limit buy at the signal's close plus this much
            if ceiling is not None and o > sig_close * (1 + ceiling):
                if not cfg.get("wait") or s.l[i] > sig_close * (1 + ceiling):
                    continue                             # opened above the limit: skipped (or never came back to it that day)
                o = sig_close * (1 + ceiling)            # the order waited and filled at the limit later that day
            gap = cfg["stop"] * atr
            if unlimited or cfg["size"] == "flat":
                amt = 10_000.0
            elif cfg["size"] == "tenth":
                amt = equity / 10
            else:                                        # a stop-loss costs 0.5% of the account; never above 15% in one stock
                amt = min(0.005 * equity * o / gap, 0.15 * equity)
            if not unlimited:
                amt = min(amt, cash / (1 + cost))
                if amt < 0.03 * equity:                  # too little cash left for a real position
                    continue
            q = amt / o if unlimited else int(amt / o)
            if q <= 0:
                continue
            cash -= q * o * (1 + cost)
            pos[x] = {"q": q, "in": o, "d": d, "i": i, "stop": o - gap, "top": o, "rule": rule, "atr": atr, "ltp": o, "gap": first}
        for x in list(pos):
            s, p = S[x], pos[x]
            i = s.idx.get(d)
            if i is None:
                continue
            if i > p["i"] and s.o[i] < p["stop"]:
                sells.pop(x, None)
                close(x, s.o[i], d, "stop")
                continue
            if s.l[i] <= p["stop"]:
                sells.pop(x, None)
                close(x, p["stop"], d, "stop")
                continue
            c, n = s.c[i], i - p["i"]
            p["ltp"], p["top"] = c, max(p["top"], c)
            if cfg["trail"]:
                p["stop"] = max(p["stop"], p["top"] - cfg["trail"] * s.atr[i])
            if cfg["bounce"] and c > s.sma5[i]:
                sells[x] = "bounce"
            elif cfg["ema_exit"] and n >= 3 and c < s.e20[i]:
                sells[x] = "20-day average"
            elif cfg["max_hold"] and n >= cfg["max_hold"]:
                sells[x] = "time"
            elif cfg["dud"] and n == cfg["dud"] and c < p["in"] + p["atr"]:
                sells[x] = "going nowhere"
        val = sum(p["q"] * p["ltp"] for p in pos.values())
        equity = cash + val
        invested += val / equity if equity > 0 else 0
        curve.append((d, equity))
        held[d] = set(pos)
        buys = candidates(d, cfg, rnd)
    for x in list(pos):
        close(x, pos[x]["ltp"], days[-1], "still open")
    return {"curve": curve, "trades": trades, "held": held, "invested": invested / len(days)}


def sharpe(curve):
    r = [b[1] / a[1] - 1 for a, b in zip(curve, curve[1:])]
    sd = statistics.pstdev(r)
    return round(statistics.fmean(r) / sd * 250 ** 0.5, 2) if sd else 0


def summary(res):
    t = res["trades"]
    out = {**curve_stats(res["curve"]), **trade_stats(t), "sharpe": sharpe(res["curve"]), "invested_pct": round(100 * res["invested"])}
    if t:
        out["vs_nifty_pct"] = round(100 * statistics.fmean(x["ret"] - x["mkt"] for x in t), 2)
        out["avg_days"] = round(statistics.fmean(x["days"] for x in t), 1)
        g = sorted((x["pnl"] for x in t), reverse=True)
        out["top5_pnl"], out["pnl"] = round(sum(g[:5])), round(sum(g))
        why = {}
        for x in t:
            why.setdefault(x["why"], []).append(x["ret"])
        out["why"] = {k: [len(v), round(100 * statistics.fmean(v), 2)] for k, v in why.items()}
    return out


def job(a):
    kind, label, cfg, period, seed = a
    if kind == "account":
        r = account(cfg, period, seed)
    elif kind == "every":
        r = account(cfg, period, unlimited=True)
        return kind, label, period, seed, {k: v for k, v in summary(r).items() if k not in ("total_pct", "per_year_pct", "max_drop_pct", "years", "sharpe", "invested_pct", "pnl", "top5_pnl")}, None, None
    elif kind == "vision":
        lo, hi = PERIODS[period]
        days = [d for d in W["N"].d if lo <= d <= hi]
        curve, n = momentum_account(W["S"], days, lambda d: W["mkt"][200].get(d, False), **cfg)
        return kind, label, period, seed, {**curve_stats(curve), "trades": n, "sharpe": sharpe(curve)}, curve, None
    elif kind == "nifty":
        N = W["N"]
        lo, hi = PERIODS[period]
        curve = [(d, c) for d, c in zip(N.d, N.c) if lo <= d <= hi]
        return kind, label, period, seed, {**curve_stats(curve), "sharpe": sharpe(curve)}, curve, None
    elif kind == "equal":                                # every qualified stock in equal amounts: what these stock lists gave with no skill
        lo, hi = PERIODS[period]
        v, curve = CAPITAL, []
        days = [d for d in W["N"].d if lo <= d <= hi]
        for p, d in zip(days, days[1:]):
            r = []
            for s in W["S"].values():
                i, j = s.idx.get(p), s.idx.get(d)
                if i is not None and j is not None and i >= 205 and (s.liquid(i) or not W["liq"]):
                    r.append(s.c[j] / s.c[i] - 1)
            v *= 1 + (statistics.fmean(r) if r else 0)
            curve.append((d, v))
        return kind, label, period, seed, {**curve_stats(curve), "sharpe": sharpe(curve)}, curve, None
    elif kind == "gaps":                                 # every signal of the rules, grouped by how the stock opened
        t = account(cfg, period, unlimited=True)["trades"]
        out = {}
        for name, lo, hi in GAPS:
            g = [x for x in t if lo <= x["gap"] < hi]
            out[name] = {**trade_stats(g), "vs_nifty_pct": round(100 * statistics.fmean(x["ret"] - x["mkt"] for x in g), 2) if g else None}
        return kind, label, period, seed, out, None, None
    keep = r["held"] if seed == 0 else None
    return kind, label, period, seed, summary(r), r["curve"] if seed == 0 else None, {d: sorted(v) for d, v in keep.items()} if keep else None


JARVIS_LIVE = dict(JARVIS_NOW, rules=("R2", "R3"), order="strength")     # Jarvis since 24 Dec 2026
GAPS = [("opened lower", -9, 0), ("up 0 to 0.5%", 0, 0.005), ("up 0.5 to 1%", 0.005, 0.01), ("up 1 to 2%", 0.01, 0.02),
        ("up 2 to 3%", 0.02, 0.03), ("up 3 to 5%", 0.03, 0.05), ("up more than 5%", 0.05, 9)]


def jobs_ceiling(period, seeds):
    """A limit buy at the signal's close plus a ceiling, instead of buying at the open whatever the price."""
    A = [("No ceiling", JARVIS_LIVE)]
    for c in (0.0, 0.005, 0.01, 0.02, 0.03, 0.05):
        A += [(f"Ceiling {100 * c:g}%, skip", dict(JARVIS_LIVE, ceiling=c)),
              (f"Ceiling {100 * c:g}%, order waits the day", dict(JARVIS_LIVE, ceiling=c, wait=True))]
    out = [("account", n, c, period, 0) for n, c in A] + [("every", n, c, period, 0) for n, c in A]
    out += [("gaps", "Jarvis rules", JARVIS_LIVE, period, 0), ("gaps", "Old rules", JARVIS_NOW, period, 0), ("nifty", "NIFTY 50", None, period, 0)]
    out += [("account", n + " | luck", dict(c, miss=0.2), period, k) for n, c in A for k in range(1, seeds + 1)]
    return out


def jobs(period, seeds):
    J = JARVIS_NOW
    A = [("Jarvis today", J), ("Jarvis new (dip, trailing stop)", JARVIS_NEW), ("Jarvis new (dip, sell on bounce)", JARVIS_NEW_BOUNCE),
         ("Ultron new (breakout)", ULTRON_NEW),
         # one change at a time, from today's rules
         ("Today + drop R1", dict(J, rules=("R2", "R3"))),
         ("Today + drop R1, rank by strength", dict(J, rules=("R2", "R3"), order="strength")),
         ("Today + don't chase", dict(J, chase=True)),
         ("Today + trailing stop, no 20-day exits", dict(J, ema_exit=False, max_hold=None, trail=3.0, dud=20)),
         ("Today + size by risk", dict(J, size="risk")),
         ("Today + max 3 per sector", dict(J, sector=3)),
         ("Today's exits, breakouts only", dict(J, rules=("R2",))),
         # the two new bots with one part taken out
         ("Ultron new, chasing allowed", dict(ULTRON_NEW, chase=False)),
         ("Ultron new, today's exits", dict(ULTRON_NEW, ema_exit=True, max_hold=20, trail=None, dud=None)),
         ("Ultron new, no market filter", dict(ULTRON_NEW, market=None)),
         ("Ultron new, no sector limit", dict(ULTRON_NEW, sector=None)),
         ("Jarvis new trail, no market filter", dict(JARVIS_NEW, market=None)),
         ("Jarvis new bounce, no market filter", dict(JARVIS_NEW_BOUNCE, market=None)),
         ("Jarvis new trail, no strength test", dict(JARVIS_NEW, strong=False)),
         ]
    A += [(n + ", double costs", dict(c, cost=2 * COST_PCT)) for n, c in A[:4]]
    # second round, thought of only after seeing the first results (so less trustworthy)
    B = dict(J, rules=("R2", "R3"), order="strength")
    A += [("2nd: drop R1, by strength, trailing stop", dict(B, ema_exit=False, max_hold=None, trail=3.0, dud=20)),
          ("2nd: drop R1, by strength, risk size", dict(B, size="risk")),
          ("2nd: breakouts by strength, today's exits", dict(B, rules=("R2",))),
          ("2nd: MACD trend by strength, today's exits", dict(B, rules=("R3",))),
          ("2nd: breakouts by strength, trailing stop", dict(B, rules=("R2",), ema_exit=False, max_hold=None, trail=3.0, dud=20))]
    for t in (2.0, 2.5, 3.5, 4.0):
        A += [(f"Ultron new, trail {t}", dict(ULTRON_NEW, trail=t)), (f"Jarvis new, trail {t}", dict(JARVIS_NEW, trail=t))]
    for g, m in ((0.04, 65), (0.08, 75), (0.10, 80)):
        A.append((f"Ultron new, chase limit {g:.0%}/RSI {m}", dict(ULTRON_NEW, max_gap=g, max_rsi=m)))
    out = [("account", n, c, period, 0) for n, c in A] + [("every", n, c, period, 0) for n, c in A[:18]]
    out += [("every", f"Only {r}", dict(J, rules=(r,)), period, 0) for r in ("R1", "R2", "R3")]
    out += [("vision", "Vision", {}, period, 0), ("vision", "Vision top 15", dict(top=15, keep=30), period, 0),
            ("nifty", "NIFTY 50", None, period, 0), ("equal", "All stocks, equal amounts", None, period, 0)]
    # Which signals get the free slots is partly luck. Every row is replayed `seeds` times with a random fifth of the
    # signals missing; the middle result says more than any single replay.
    out += [("account", n + " | luck", dict(c, miss=0.2), period, k) for n, c in A for k in range(1, seeds + 1)]
    return out


def main(path, out, universe, seeds=30, workers=2, what="lineup"):
    js = [j for p in PERIODS for j in (jobs_ceiling if what == "ceiling" else jobs)(p, int(seeds))]
    with ProcessPoolExecutor(int(workers), initializer=init, initargs=(path, universe)) as ex:
        rows = list(ex.map(job, js, chunksize=4))
    full = {n for _, n, *_ in js[:4]} | {"Vision", "NIFTY 50", "All stocks, equal amounts"}
    doc = [dict(zip(("kind", "name", "period", "seed", "stats"), r)) for r in rows]
    for x, r in zip(doc, rows):
        if r[1] in full and r[5]:
            x["curve"], x["held"] = [(d, round(v, 1)) for d, v in r[5]], r[6]
    with gzip.open(out, "wt", encoding="utf-8") as f:
        json.dump({"universe": universe, "rows": doc, "jumps": jumps(path)}, f)


def jumps(path):
    """One-day moves too big to be real trading (a demerger or a split Yahoo has not adjusted)."""
    with gzip.open(path, "rt", encoding="utf-8") as f:
        doc = json.load(f)
    return [(x, b[0], round(b[4] / a[4] - 1, 3)) for x, bars in doc["bars"].items() for a, b in zip(bars, bars[1:])
            if b[0] >= "2017-01-01" and abs(b[4] / a[4] - 1) > 0.3]


if __name__ == "__main__":
    main(*sys.argv[1:])
