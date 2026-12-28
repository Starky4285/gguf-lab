"""Past-data test of two ideas the bots did not cover (28 Dec 2026). Test only: no bot reads this file.

    python -m engine.gap_bt candles.json.gz gap-test/filings.json.gz out.json

Drift    buy a stock the morning after its results made it jump, and hold for weeks.
Quality  hold steady companies: high return on shareholders' funds, low debt, low price swings.

Figures count only from the moment the exchange published them. Fills as in the live engine: next open, stops at the
stop (or a lower open), COST_PCT a side, whole shares, valued at every close.

Pass marks, written down before the first run. An idea goes live only if, in BOTH periods (2018-22 and 2023-26):
  Drift    1. the middle of 30 replays beats NIFTY after costs, 2. its average trade beats the average stock of the
           list over the same days, 3. it still beats NIFTY with double costs, 4. most neighbouring settings beat NIFTY.
  Quality  1. the middle replay beats NIFTY, 2. return per unit of swing (Sharpe) beats both NIFTY and the whole list
           held in equal amounts, 3. its biggest drop is smaller than the whole list's, 4. most neighbours agree.
Today's stock lists flatter every result (failed companies are missing), which is why the whole list is a yardstick.
"""
import gzip
import json
import os
import statistics as st
import sys
from bisect import bisect_right
from concurrent.futures import ProcessPoolExecutor

import numpy as np

from .backtest import Series, curve_stats
from .config import COST_PCT
from .lineup_bt import clean, sharpe

PERIODS = {"2018-22": ("2018-01-01", "2022-12-31"), "2023-26": ("2023-01-01", "9999"),
           "Aug 2023-26": ("2023-08-01", "9999")}              # company accounts are only available from here
CAPITAL = 100_000.0
FIN = {"Financial Services"}
G = {}

DRIFT = dict(jump=0.05, volx=2.0, top_half=True, profit=True, hold=40, stop=3.0, market=50, slots=10, order="jump")
QUALITY = dict(kind="quality", top=15, keep=30, roe=0.15, de=0.5, market=None)


def read(p):
    with gzip.open(p, "rt", encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------------------------------------- data
def load_all(candles, filings):
    doc, fil = read(candles), read(filings)
    N = Series("NIFTY", doc["nifty"])
    days, ix = N.d, N.idx
    names = sorted(doc["bars"])
    T, K = len(days), len(names)
    M = {k: np.full((K, T), np.nan) for k in ("o", "h", "l", "c", "volx", "turn", "atr", "e200", "sd")}
    for a, x in enumerate(names):
        s = Series(x, clean(x, doc["bars"][x]))
        own = [(j, ix[d]) for j, d in enumerate(s.d) if d in ix]
        if not own:
            continue
        j, t = map(np.array, zip(*own))
        c = np.array(s.c)
        r = np.zeros(len(c))
        r[1:] = np.log(c[1:] / c[:-1])
        cs, cq = np.cumsum(r), np.cumsum(r * r)
        sd = np.full(len(c), np.nan)
        if len(c) > 260:
            m = (cs[252:] - cs[:-252]) / 252
            sd[252:] = np.sqrt(np.maximum((cq[252:] - cq[:-252]) / 252 - m * m, 0))
        for k, v in (("o", s.o), ("h", s.h), ("l", s.l), ("c", s.c), ("volx", s.volx), ("turn", s.turn), ("atr", s.atr), ("e200", s.e200), ("sd", sd)):
            M[k][a, t] = np.array(v, dtype=float)[j]
    ff = M["c"].copy()                                      # last known close, to value a holding on a day without a candle
    for t in range(1, T):
        ff[:, t] = np.where(np.isnan(ff[:, t]), ff[:, t - 1], ff[:, t])
    wl = set(doc["watchlist"])
    G.update(M=M, ff=ff, days=days, ix=ix, names=names, row={x: a for a, x in enumerate(names)}, N=N, sector=doc["sector"],
             nc=np.array(N.c), no=np.array(N.o))
    G["ok"] = ((M["turn"] >= 25e7) | np.array([x in wl for x in names])[:, None]) & (M["c"] >= 50)
    G["mkt"] = {p: [bool(e[i] and N.c[i] > e[i]) for i in range(T)] for p, e in ((50, N.e50), (200, N.e200))}
    acc = filings.replace("filings", "accounts")
    figures(read(acc)["fil"] if os.path.exists(acc) else [])
    events(fil)
    return fil


def figures(rows):
    """Quarterly profits and yearly accounts per stock, each with the time it was published."""
    Q, Y = {}, {}
    for s, t, q, con, f in rows:
        def pick(keys, lo, hi):
            for k in keys:
                for a, b, v in f.get(k, []):
                    if b == q and a:
                        n = (np.datetime64(b) - np.datetime64(a)).astype(int)
                        if lo <= n <= hi:
                            return v
            return None

        def inst(*keys):
            for k in keys:
                for a, b, v in f.get(k, []):
                    if b == q and not a:
                        return v
            return None
        np_ = pick(("npo", "np", "np2"), 80, 100)
        if np_ is not None:
            Q.setdefault(s, []).append((t, q, con, np_, pick(("rev",), 80, 100), pick(("pbx", "pbt"), 80, 100)))
        if q[5:7] == "03":
            y = pick(("npo", "np", "np2"), 350, 380)
            eq = inst("eqo", "eq")
            if eq is None and inst("cap") is not None and inst("res") is not None:
                eq = inst("cap") + inst("res")
            debt = [inst(k) for k in ("debtc", "debtn", "debt")]
            debt = sum(x for x in debt if x is not None) if any(x is not None for x in debt) else None
            if y is not None and eq:
                Y.setdefault(s, []).append((t, q, con, y, eq, debt, pick(("cfo",), 350, 380)))
    for d in (Q, Y):
        for s in d:
            d[s].sort(key=lambda r: r[0])
    G["Q"], G["Y"] = Q, Y


def growth(s, upto, since):
    """Year-on-year profit growth of the newest quarter published in (since, upto]: 'up', 'down' or None (not known)."""
    rows = [r for r in G["Q"].get(s, []) if r[0] <= upto]
    new = [r for r in rows if r[0] >= since]
    if not new:
        return None
    q = max(r[1] for r in new)
    for con in (1, 0):
        now = [r for r in new if r[1] == q and r[2] == con]
        old = [r for r in rows if r[1] == f"{int(q[:4]) - 1}{q[4:]}" and r[2] == con]
        if now and old:
            return "up" if now[-1][3] > 0 and now[-1][3] > old[-1][3] else "down"
    return None


def events(fil):
    """The first close that knows the results, and how far the stock moved against NIFTY by then."""
    days, ix, row, M, nc = G["days"], G["ix"], G["row"], G["M"], G["nc"]
    ann, first = {}, {}
    for s, t, desc, sure in fil["ann"]:
        ann.setdefault(s, []).append((t, sure, desc))
    for s, t, q, con, f in fil["fil"]:
        first.setdefault(s, []).append(t)
    out, how = [], {"announcement": 0, "filing": 0, "none": 0}
    for s, d in sorted(map(tuple, fil["meet"])):
        if s not in row:
            continue
        end = str(np.datetime64(d) + np.timedelta64(1, "D"))
        a = sorted(t for t, sure, desc in ann.get(s, []) if d <= t[:10] <= end and (sure or "outcome" in desc.lower()))
        b = sorted(t for t in first.get(s, []) if d <= t[:10] <= str(np.datetime64(d) + np.timedelta64(2, "D")))
        if not b and not any(sure for t, sure, _ in ann.get(s, []) if d <= t[:10] <= end):
            how["none"] += 1
            continue
        t = min(a[:1] + b[:1])
        how["announcement" if a and t == a[0] else "filing"] += 1
        i = bisect_right(days, t[:10]) - 1                  # last session on or before the day it came out
        same = i >= 0 and days[i] == t[:10]
        if same and t[11:16] <= "15:00":
            base, e = i - 1, i
        elif same and t[11:16] < "15:30":
            base, e = i - 1, i + 1
        else:
            base, e = i, i + 1
        if base < 205 or e >= len(days) - 1:
            continue
        k = row[s]
        c0, c1, h, l = M["c"][k, base], M["c"][k, e], M["h"][k, e], M["l"][k, e]
        if np.isnan([c0, c1, h, l]).any() or not M["atr"][k, e] > 0:
            continue
        jump = c1 / c0 - nc[e] / nc[base]
        if abs(jump) > 0.5:
            continue
        out.append({"s": s, "k": k, "e": e, "jump": float(jump), "volx": float(np.nan_to_num(M["volx"][k, e])),
                    "top": bool(h > l and (c1 - l) / (h - l) >= 0.5), "ok": bool(G["ok"][k, e]),
                    "g": growth(s, days[e] + "T16:00", str(np.datetime64(d) - np.timedelta64(1, "D")))})
    seen, ev = set(), []                                    # one event per stock and session
    for x in out:
        if (x["k"], x["e"]) not in seen:
            seen.add((x["k"], x["e"]))
            ev.append(x)
    G["ev"], G["how"] = ev, how
    G["near"] = {(x["k"], x["e"] + n) for x in ev for n in range(-4, 5)}


# ---------------------------------------------------------------------------------------------- event study
H = (5, 10, 20, 40, 60)


def study():
    M, T, ok = G["M"], len(G["days"]), G["ok"]
    avg = {}

    def ex(k, e, h):                                        # return from the next open, over the average stock of the list
        if e + h >= T:
            return None
        if (e, h) not in avg:
            with np.errstate(invalid="ignore"):
                r = M["c"][:, e + h] / M["o"][:, e + 1] - 1
            r = r[ok[:, e] & ~np.isnan(r) & (abs(r) < 1.5)]
            avg[e, h] = r.mean() if len(r) > 20 else np.nan
        r = M["c"][k, e + h] / M["o"][k, e + 1] - 1
        return r - avg[e, h] if abs(r) < 1.5 and avg[e, h] == avg[e, h] else None
    ev = [x for x in G["ev"] if x["ok"]]
    groups = {f"results, {n}": [x for x in ev if a <= x["jump"] < b] for n, a, b in
              (("fell 5% or more", -9, -.05), ("fell 2-5%", -.05, -.02), ("within 2%", -.02, .02), ("rose 2-5%", .02, .05), ("rose 5% or more", .05, 9))}
    up = groups["results, rose 5% or more"]
    groups.update({"rose 5%+, profit up": [x for x in up if x["g"] == "up"], "rose 5%+, profit down": [x for x in up if x["g"] == "down"],
                   "rose 5%+, busy day, strong close": [x for x in up if x["volx"] >= 2 and x["top"]],
                   "THE RULE (also profit not known to be down)": [x for x in up if x["volx"] >= 2 and x["top"] and x["g"] != "down"],
                   "rose 3%+": [x for x in ev if x["jump"] >= .03], "rose 8%+": [x for x in ev if x["jump"] >= .08]})
    other = []                                              # same-size jumps on busy days with no results near
    c, nc = M["c"], G["nc"]
    for e in range(206, T - 1):
        with np.errstate(invalid="ignore"):
            j = c[:, e] / c[:, e - 1] - nc[e] / nc[e - 1]
            hit = np.where((j >= .05) & (j < .5) & (M["volx"][:, e] >= 2) & ok[:, e] & ((c[:, e] - M["l"][:, e]) >= .5 * (M["h"][:, e] - M["l"][:, e])))[0]
        other += [{"k": int(k), "e": e} for k in hit if (int(k), e) not in G["near"]]
    groups["same jump, no results"] = other
    out = {}
    for p, (a, b) in PERIODS.items():
        for n, g in groups.items():
            g = [x for x in g if a <= G["days"][x["e"]] <= b]
            line = {"n": len(g)}
            for h in H:
                v = [(r, G["days"][x["e"]][:7]) for x in g if (r := ex(x["k"], x["e"], h)) is not None]
                if len(v) < 15:
                    continue
                by = {}
                for r, m in v:
                    by.setdefault(m, []).append(r)
                mm = [st.mean(x) for x in by.values()]
                rs = [r for r, _ in v]
                line[h] = [round(100 * st.mean(rs), 2), round(100 * st.median(rs), 2), round(st.mean(mm) / (st.stdev(mm) / len(mm) ** .5), 1) if len(mm) > 2 else 0]
            out.setdefault(p, {})[n] = line
    return out


# ---------------------------------------------------------------------------------------------- accounts
def span(p):
    a, b = PERIODS[p]
    t = [i for i, d in enumerate(G["days"]) if a <= d <= b]
    return t[0], t[-1]


def drift(cfg, period, seed=0):
    M, ff, T0 = G["M"], G["ff"], span(period)
    rnd, cost, slots = np.random.default_rng(seed), cfg.get("cost", COST_PCT), cfg["slots"]
    by = {}
    for x in G["ev"]:
        if x["ok"] and x["jump"] >= cfg["jump"] and x["volx"] >= cfg["volx"] and (x["top"] or not cfg["top_half"]) and not (cfg["profit"] and x["g"] == "down") \
                and not (cfg["market"] and not G["mkt"][cfg["market"]][x["e"]]) and not (seed and rnd.random() < 0.2):
            by.setdefault(x["e"], []).append(x)
    cash, pos, curve, trades, sell, busy = CAPITAL, {}, [], [], set(), 0.0
    park, fund = cfg.get("park"), 0.0                       # park: money waiting for a trade sits in a NIFTY fund (units held)

    def close(k, px, t, why):
        nonlocal cash
        q, inn, t0, _ = pos.pop(k)
        cash += q * px * (1 - cost)
        trades.append((px * (1 - cost) / (inn * (1 + cost)) - 1, t - t0, why, k, t0, t))
    for t in range(T0[0], T0[1] + 1):
        for k in list(sell):
            if M["o"][k, t] > 0:
                sell.discard(k)
                close(k, M["o"][k, t], t, "time")
        eq = cash + fund * G["nc"][t - 1] + sum(p[0] * ff[k, t - 1] for k, p in pos.items())
        n0 = G["no"][t]
        for x in sorted(by.get(t - 1, []), key=lambda x: -x["jump"]):
            k, o = x["k"], M["o"][x["k"], t]
            if k in pos or not o > 0 or len(pos) >= slots:
                continue
            short = eq / slots * (1 + cost) - cash
            if fund and short > 0:                          # sell part of the fund to pay for it
                u = min(fund, short / (n0 * (1 - cost)))
                fund, cash = fund - u, cash + u * n0 * (1 - cost)
            q = int(min(eq / slots, cash / (1 + cost)) / o)
            if q * o < 0.03 * eq:
                continue
            cash -= q * o * (1 + cost)
            pos[k] = (q, o, t, o - cfg["stop"] * M["atr"][k, t - 1] if cfg["stop"] else 0)
        if park and cash > 0.02 * eq:
            u = cash / (n0 * (1 + cost))
            fund, cash = fund + u, cash - u * n0 * (1 + cost)
        for k in list(pos):
            q, inn, t0, stop = pos[k]
            if not M["c"][k, t] > 0:
                continue
            if stop and M["l"][k, t] <= stop:
                sell.discard(k)
                close(k, min(stop, M["o"][k, t]) if t > t0 else stop, t, "stop")
            elif t - t0 >= cfg["hold"]:
                sell.add(k)
        val = sum(p[0] * ff[k, t] for k, p in pos.items())
        rest = cash + fund * G["nc"][t]
        busy += val / (rest + val)
        curve.append((G["days"][t], rest + val))
    for k in list(pos):
        close(k, ff[k, T0[1]], T0[1], "open")
    s = stats(curve)
    r = [x[0] for x in trades]
    s.update(trades=len(r), invested=round(100 * busy / len(curve)), win=round(100 * sum(x > 0 for x in r) / max(len(r), 1)), avg=round(100 * float(np.mean(r)), 2) if r else 0)
    return s, curve


def accounts(s, t):
    """(return on shareholders' funds, debt/equity, profit grew?) known at the close of session t."""
    rows = [r for r in G["Y"].get(s, []) if r[0] <= G["days"][t] + "T16:00"]
    if not rows:
        return None
    q = max(r[1] for r in rows)
    if (np.datetime64(G["days"][t]) - np.datetime64(q)).astype(int) > 550:
        return None                                         # stale accounts
    for con in (1, 0):
        now = [r for r in rows if r[1] == q and r[2] == con]
        if now:
            r = now[-1]
            old = [x for x in rows if x[1] == f"{int(q[:4]) - 1}{q[4:]}" and x[2] == con]
            return (r[3] / r[4] if r[4] > 0 else -1), ((r[5] or 0) / r[4] if r[4] > 0 else 9), (r[3] > old[-1][3] if old else None), r[5] is not None
    return None


def rank(cfg, t, skip):
    """Stocks best first at the close of session t."""
    M, out = G["M"], []
    for k in np.where(G["ok"][:, t] & (M["sd"][:, t] > 0))[0]:
        s = G["names"][k]
        if k in skip:
            continue
        c, sd = M["c"][k, t], M["sd"][k, t]
        mom = c / M["c"][k, t - 126] / 2 + c / M["c"][k, t - 252] / 2 - 1 if t >= 252 else np.nan
        if cfg["kind"] == "vision":
            if mom == mom and c >= M["e200"][k, t]:
                out.append((-mom, k))
            continue
        if cfg["kind"] == "lowvol":
            if not cfg.get("up") or c >= M["e200"][k, t]:
                out.append((sd, k))
            continue
        a = accounts(s, t)
        if not a:
            continue
        roe, de, grew, _ = a
        fin = G["sector"].get(s) in FIN
        if roe < cfg["roe"] or roe > 2 or (not fin and (de > cfg["de"] or not a[3])) or (cfg.get("grew") and grew is False):
            continue
        if cfg.get("up") and not c >= M["e200"][k, t]:
            continue
        out.append(({"quality": sd, "roe": -roe, "qmom": -mom if mom == mom else 9}[cfg["kind"]], k))
    out.sort()
    return [k for _, k in out]


def rotate(cfg, period, seed=0):
    M, ff, (t0, t1) = G["M"], G["ff"], span(period)
    cost, top = cfg.get("cost", COST_PCT), cfg["top"]
    skip = set(np.where(np.random.default_rng(seed).random(len(G["names"])) < 0.2)[0]) if seed else set()
    cash, hold, curve, n, sizes = CAPITAL, {}, [], 0, []
    for t in range(t0, t1 + 1):
        if t == t0 or G["days"][t][:7] != G["days"][t - 1][:7]:
            on = not cfg["market"] or G["mkt"][cfg["market"]][t - 1]
            order = rank(cfg, t - 1, skip) if on else []
            sizes.append(len(order))
            stay = set(order[:cfg["keep"]])
            for k in [k for k in hold if k not in stay]:
                if M["o"][k, t] > 0:
                    cash += hold.pop(k) * M["o"][k, t] * (1 - cost)
                    n += 1
            eq = cash + sum(q * ff[k, t - 1] for k, q in hold.items())
            for k in order[:cfg["keep"]]:
                if len(hold) >= top:
                    break
                o = M["o"][k, t]
                if k in hold or not o > 0:
                    continue
                if cfg.get("bad") and G["blocked"](G["names"][k], t - 1, cfg["bad"]):      # engine/badresults_bt.py
                    continue
                q = int(min(eq / top, cash / (1 + cost)) / o)
                if q > 0:
                    hold[k] = q
                    cash -= q * o * (1 + cost)
                    n += 1
        curve.append((G["days"][t], cash + sum(q * ff[k, t] for k, q in hold.items())))
    s = stats(curve)
    s.update(trades=n, eligible=round(st.mean(sizes)))
    return s, curve


def stats(curve):
    return {**curve_stats(curve), "sharpe": sharpe(curve)}


def yardstick(kind, period):
    t0, t1 = span(period)
    if kind == "nifty":
        curve = [(G["days"][t], float(G["nc"][t])) for t in range(t0, t1 + 1)]
    else:                                                   # every qualified stock in equal amounts, daily
        v, curve, c = CAPITAL, [], G["M"]["c"]
        for t in range(t0, t1 + 1):
            with np.errstate(invalid="ignore"):
                r = c[:, t] / c[:, t - 1] - 1
            r = r[G["ok"][:, t - 1] & ~np.isnan(r)]
            v *= 1 + r.mean()
            curve.append((G["days"][t], v))
    return stats(curve), curve


def job(a):
    kind, name, cfg, period, seed = a
    s, curve = drift(cfg, period, seed) if kind == "drift" else rotate(cfg, period, seed) if kind == "rotate" else yardstick(kind, period)
    return kind, name, period, seed, s, [round(v, 1) for _, v in curve] if seed == 0 else None


def rows():
    D, Q = DRIFT, QUALITY
    V = dict(kind="vision", top=10, keep=20, market=200)
    A = [("drift", "Drift: the rule", D), ("drift", "Drift, double costs", dict(D, cost=2 * COST_PCT))]
    A += [("drift", "Drift, " + n, dict(D, **c)) for n, c in (
        ("jump 3%", {"jump": .03}), ("jump 8%", {"jump": .08}), ("hold 20", {"hold": 20}), ("hold 60", {"hold": 60}), ("no stop", {"stop": None}),
        ("stop 2 ATR", {"stop": 2.0}), ("no market filter", {"market": None}), ("NIFTY 200-day filter", {"market": 200}), ("any volume", {"volx": 0}),
        ("any close", {"top_half": False}), ("profit ignored", {"profit": False}), ("15 stocks", {"slots": 15}), ("6 stocks", {"slots": 6}))]
    # Second round, thought of only after the rule above had failed (its money sat idle 60% of the time), so less
    # trustworthy: the same buys, with waiting money in a NIFTY fund. The question is whether the trades beat NIFTY.
    P = dict(D, park=True, market=None)
    A += [("drift", "2nd: drift + NIFTY fund" + n, dict(P, **c)) for n, c in (
        ("", {}), (", double costs", {"cost": 2 * COST_PCT}), (", 50-day filter", {"market": 50}), (", jump 3%", {"jump": .03}), (", jump 8%", {"jump": .08}),
        (", hold 20", {"hold": 20}), (", hold 60", {"hold": 60}), (", no stop", {"stop": None}), (", stop 2 ATR", {"stop": 2.0}), (", any volume and close", {"volx": 0, "top_half": False}),
        (", 15 stocks", {"slots": 15}), (", 6 stocks", {"slots": 6}))]
    A += [("rotate", "Quality: the rule", Q), ("rotate", "Quality, double costs", dict(Q, cost=2 * COST_PCT))]
    A += [("rotate", "Quality, " + n, dict(Q, **c)) for n, c in (
        ("10 stocks", {"top": 10, "keep": 20}), ("20 stocks", {"top": 20, "keep": 40}), ("ROE 12%", {"roe": .12}), ("ROE 20%", {"roe": .20}),
        ("debt up to 1x", {"de": 1.0}), ("debt under 0.2x", {"de": .2}), ("profit must have grown", {"grew": True}), ("above 200-day average", {"up": True}),
        ("cash below NIFTY 200-day", {"market": 200}))]
    L = dict(Q, kind="lowvol")
    A += [("rotate", "Low swings, " + n, dict(L, **c)) for n, c in (
        ("double costs", {"cost": 2 * COST_PCT}), ("10 stocks", {"top": 10, "keep": 20}), ("20 stocks", {"top": 20, "keep": 40}), ("30 stocks", {"top": 30, "keep": 60}),
        ("above 200-day average", {"up": True}), ("cash below NIFTY 200-day", {"market": 200}))]
    A += [("rotate", "Low swings only (no accounts)", L), ("rotate", "Highest ROE first", dict(Q, kind="roe")),
          ("rotate", "Quality, strongest 6-12 months first", dict(Q, kind="qmom")), ("rotate", "Vision today", V)]
    return A


def main(candles, filings, out, workers=4):
    fil = load_all(candles, filings)
    res = {"how": G["how"], "events": len(G["ev"]), "known_growth": sum(x["g"] is not None for x in G["ev"]), "stocks_with_accounts": len(G["Y"]),
           "last_day": G["days"][-1], "log": fil["log"], "study": study()}
    js = [(k, n, c, p, s) for p in PERIODS for k, n, c in rows() for s in range(31)] + [(k, n, None, p, 0) for p in PERIODS for k, n in (("nifty", "NIFTY 50"), ("equal", "Whole list, equal amounts"))]
    import multiprocessing as mp
    with ProcessPoolExecutor(int(workers), mp_context=mp.get_context("fork")) as ex:
        done = list(ex.map(job, js, chunksize=8))
    tab, curves = {}, {}
    for kind, n, p, seed, s, c in done:
        tab.setdefault(p, {}).setdefault(n, []).append(s)
        if c:
            curves.setdefault(p, {})[n] = c
    res["table"] = {p: {n: summary(v) for n, v in d.items()} for p, d in tab.items()}
    res["mix"] = {p: mixes(d, p) for p, d in curves.items()}
    with open(out, "w") as f:
        json.dump(res, f, indent=0)
    with open(out.replace(".json", ".md"), "w") as f:
        f.write(text(res))


def summary(v):
    luck = v[1:] or v
    mid = {k: round(st.median(x[k] for x in luck), 2) for k in ("total_pct", "per_year_pct", "max_drop_pct", "sharpe", *[k for k in ("trades", "win", "avg", "invested", "eligible") if k in v[0]])}
    tot = sorted(x["total_pct"] for x in luck)
    return {"full": v[0], "mid": mid, "low": tot[len(tot) // 10], "high": tot[-1 - len(tot) // 10]}


def mixes(c, p):
    """How each idea moves with Vision, and what half-and-half would have done."""
    def rets(x):
        x = np.array(x)
        return x[1:] / x[:-1] - 1

    def month(x, m):
        x = np.array(x)
        return np.array([x[b] / x[a] - 1 for a, b in m])
    a, _ = span(p)
    days = G["days"][a:a + len(c["Vision today"])]
    ends = [i for i in range(len(days)) if i == len(days) - 1 or days[i][:7] != days[i + 1][:7]]
    m = list(zip(ends, ends[1:]))
    V = month(c["Vision today"], m)
    worst = np.argsort(V)[:max(5, len(V) // 6)]
    out = {}
    for n in ("Drift: the rule", "2nd: drift + NIFTY fund", "Quality: the rule", "Low swings only (no accounts)", "Quality, strongest 6-12 months first", "NIFTY 50"):
        x = month(c[n], m)
        half = np.cumprod(1 + (rets(c[n]) + rets(c["Vision today"])) / 2)
        s = stats([(d, float(v)) for d, v in zip(days[1:], half)])
        out[n] = {"corr": round(float(np.corrcoef(x, V)[0, 1]), 2), "in_visions_worst_months": round(100 * float(x[worst].mean()), 1), "vision_then": round(100 * float(V[worst].mean()), 1),
                  "half_half": [s["total_pct"], s["max_drop_pct"], s["sharpe"]]}
    return out


def text(r):
    L = [f"events {r['events']} (timed by {r['how']}), profit growth known for {r['known_growth']}, stocks with accounts {r['stocks_with_accounts']}, to {r['last_day']}", ""]
    for p, d in r["study"].items():
        L += [f"## Event study {p}: return over the average stock, % (median, t)", "", "| Group | n | " + " | ".join(map(str, H)) + " |", "|---|---|" + "---|" * len(H)]
        L += [f"| {n} | {x['n']} | " + " | ".join(f"{x[h][0]:+} ({x[h][1]:+}, {x[h][2]})" if h in x else "-" for h in H) + " |" for n, x in d.items()] + [""]
    for p, d in r["table"].items():
        L += [f"## Accounts {p}", "", "| | Middle % | 10-90% | a year | drop | Sharpe | full run | trades | win | avg | invested/eligible |", "|---|---|---|---|---|---|---|---|---|---|---|"]
        for n, x in d.items():
            m = x["mid"]
            L.append(f"| {n} | {m['total_pct']} | {x['low']} to {x['high']} | {m['per_year_pct']} | {m['max_drop_pct']} | {m['sharpe']} | {x['full']['total_pct']} | {m.get('trades', '')} | {m.get('win', '')} | {m.get('avg', '')} | {m.get('invested', m.get('eligible', ''))} |")
        L += ["", "Years: " + "; ".join(f"{n} {json.dumps(d[n]['full']['years'])}" for n in ("Drift: the rule", "2nd: drift + NIFTY fund", "Quality: the rule", "Low swings only (no accounts)", "Vision today", "NIFTY 50", "Whole list, equal amounts")), "", "With Vision: " + json.dumps(r["mix"][p]), ""]
    return "\n".join(L)


if __name__ == "__main__":
    main(*sys.argv[1:])
