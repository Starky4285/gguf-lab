"""Past-data test of candlestick patterns (29 Dec 2026). Test only: no bot reads this file.

    python -m engine.candles_data candles.json.gz
    python -m engine.candles_bt candles.json.gz out.json

Written down before the first run:
  Picking     only on 2010-17. A pattern (alone or with one of the filters below) is picked when, 5, 10 or 20 sessions after
              the next open, it beats look-alike stocks by more than the round-trip charges (0.24%), t >= 2.5, 100+ cases.
              Look-alikes: stocks in the same fifth by 5-day return on the same day, so the candle itself is what is tested.
  Confirming  the same pattern, filter and holding time must beat look-alikes by more than charges in BOTH 2018-22 and
              2023-26, with t >= 1.65 in both.
  Bot         must beat NIFTY after costs in both periods (middle of 30 replays), still do so with double costs, and beat the
              same bot buying without any pattern (same filters, stops, holding time and number of signals a day).
Fills as in the live engine: next open, stop at the stop or a lower open, COST_PCT a side, whole shares.
Today's stock lists flatter every result, the oldest years the most.
"""
import gzip
import json
import multiprocessing as mp
import sys
from concurrent.futures import ProcessPoolExecutor

import numpy as np

from .backtest import Series
from .candles import BEAR, BULL, find
from .config import COST_PCT
from .lineup_bt import clean

PERIODS = {"2010-17": ("2010-01-01", "2017-12-31"), "2018-22": ("2018-01-01", "2022-12-31"), "2023-26": ("2023-01-01", "9999")}
H = (1, 3, 5, 10, 20)
FILTERS = ("any", "uptrend", "busy day", "uptrend + busy", "strong + trending")
G = {}


def adx(h, l, c, n=14):
    """Wilder's ADX: how strongly a stock is trending, up or down."""
    T, out = len(c), np.full(len(c), np.nan)
    if T < 3 * n:
        return out
    u, d = np.diff(h, prepend=h[0]), -np.diff(l, prepend=l[0])
    pc = np.r_[c[0], c[:-1]]
    x = [np.where((u > d) & (u > 0), u, 0), np.where((d > u) & (d > 0), d, 0), np.maximum(h - l, np.maximum(abs(h - pc), abs(l - pc)))]
    s, a = [v[1:n + 1].sum() for v in x], None
    dx = []
    for i in range(n + 1, T):
        s = [s[j] - s[j] / n + x[j][i] for j in range(3)]
        dx.append(100 * abs(s[0] - s[1]) / (s[0] + s[1]) if s[0] + s[1] else 0.0)
        if len(dx) == n:
            a = sum(dx) / n
        elif len(dx) > n:
            a = (a * (n - 1) + dx[-1]) / n
        if a is not None:
            out[i] = a
    return out


def one(a):
    x, bars, ix = a
    s = Series(x, clean(x, bars))
    t = np.array([ix.get(d, -1) for d in s.d])
    o, h, l, c = (np.array(v, float) for v in (s.o, s.h, s.l, s.c))
    good = (h > l) & (np.array(s.v) > 0) & (h >= np.maximum(o, c)) & (l <= np.minimum(o, c))     # Yahoo has some empty or broken candles
    f = find(o, h, l, c, s.atr)
    for n in range(1, 3):
        good[n:] &= (h > l)[:-n]
    rules = np.zeros(len(c), bool)
    for i in range(205, len(c)):
        rules[i] = any(r in ("R2", "R3") for r in s.rules(i))
    num = lambda v: np.array([np.nan if z is None else z for z in v], float)        # noqa: E731
    F = {"o": o, "h": h, "l": l, "c": c, "volx": num(s.volx), "turn": num(s.turn), "atr": num(s.atr), "e200": num(s.e200), "adx": adx(h, l, c)}
    k = t >= 0
    return x, t[k], {n: v[k] for n, v in F.items()}, {n: (v & good)[k] for n, v in f.items()}, rules[k]


def load_all(path, workers=4):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        doc = json.load(f)
    N = Series("NIFTY", doc["nifty"])
    names = sorted(doc["bars"])
    T, K = len(N.d), len(names)
    M = {k: np.full((K, T), np.nan) for k in ("o", "h", "l", "c", "volx", "turn", "atr", "e200", "adx")}
    P = {p: np.zeros((K, T), bool) for p in BULL + BEAR}
    J = np.zeros((K, T), bool)
    with ProcessPoolExecutor(workers) as ex:
        for a, (x, t, F, f, r) in enumerate(ex.map(one, [(x, doc["bars"][x], N.idx) for x in names], chunksize=8)):
            for k, v in F.items():
                M[k][a, t] = v
            for p, v in f.items():
                P[p][a, t] = v
            J[a, t] = r
    nc, wl = np.array(N.c), set(doc["watchlist"])
    lag = lambda x, n: np.concatenate([np.full(x[..., :n].shape, np.nan), x[..., :-n]], -1)      # noqa: E731
    yr = np.array([int(d[:4]) for d in N.d])
    with np.errstate(invalid="ignore"):
        ok = (M["turn"] >= np.where(yr < 2018, 5e7, 25e7)) & (M["c"] >= 50)         # money was worth more and trading thinner before 2018
        ok |= np.array([x in wl for x in names])[:, None] & (yr >= 2018) & (M["c"] >= 50)     # as the live bots do
        r5, r126 = M["c"] / lag(M["c"], 5) - 1, M["c"] / lag(M["c"], 126) - 1
        upt, busy = M["c"] > M["e200"], M["volx"] >= 1.5
        strong = (r126 > nc / lag(nc, 126) - 1) & (M["adx"] >= 20)
        ok &= M["e200"] > 0
    ff = M["c"].copy()
    for t in range(1, T):
        ff[:, t] = np.where(np.isnan(ff[:, t]), ff[:, t - 1], ff[:, t])
    fifth = np.full((K, T), -1, np.int8)
    for t in range(T):
        i = np.where(ok[:, t] & ~np.isnan(r5[:, t]))[0]
        if len(i) >= 25:
            fifth[i[np.argsort(r5[i, t])], t] = np.arange(len(i)) * 5 // len(i)
    G.update(M=M, P=P, J=J, days=N.d, nc=nc, ok=ok, ff=ff, r126=r126, fifth=fifth, names=names,
             F={"any": ok, "uptrend": ok & upt, "busy day": ok & busy, "uptrend + busy": ok & upt & busy, "strong + trending": ok & strong},
             mkt=np.array([bool(e and c > e) for c, e in zip(N.c, N.e50)]))
    G["ex"] = {}
    for h in H:                                                     # return over look-alikes, from the next open
        r = np.full((K, T), np.nan)
        with np.errstate(invalid="ignore"):
            r[:, :-h] = M["c"][:, h:] / np.concatenate([M["o"][:, 1:T - h + 1]], 1) - 1
            r[np.abs(r) > 1] = np.nan
        x = np.full((K, T), np.nan)
        for q in range(5):
            m = (fifth == q) & ~np.isnan(r)
            n = m.sum(0)
            mean = np.where(n > 4, np.where(m, r, 0).sum(0) / np.maximum(n, 1), np.nan)
            x = np.where(m, r - mean, x)
        G["ex"][h] = (r, x)
    G["mon"] = np.array([int(d[:4]) * 12 + int(d[5:7]) for d in N.d])


def span(p):
    a, b = PERIODS[p]
    t = [i for i, d in enumerate(G["days"]) if a <= d <= b]
    return t[0], t[-1]


def line(mask, p):
    a, b = span(p)
    out = {}
    for h in H:
        r, x = G["ex"][h]
        k, t = np.where(mask[:, a:b + 1] & ~np.isnan(x[:, a:b + 1]))
        v = x[k, t + a]
        if len(v) < 30:
            continue
        m = G["mon"][t + a]
        mm = np.array([v[m == q].mean() for q in np.unique(m)])
        out[h] = [round(100 * v.mean(), 2), round(float(mm.mean() / (mm.std(ddof=1) / len(mm) ** .5)), 1) if len(mm) > 2 else 0,
                  round(100 * (r[k, t + a] > 0).mean()), len(v)]
    return out


# ---------------------------------------------------------------------------------------------- the bot
def signals(cfg):
    m = np.zeros_like(G["ok"])
    for p, f in cfg["what"]:
        m |= G["P"][p] & G["F"][f]
    return m


def bot(cfg, period, seed):
    M, ff, (t0, t1) = G["M"], G["ff"], span(period)
    rnd, cost = np.random.default_rng(seed), cfg.get("cost", COST_PCT)
    sig = G["sig"][cfg["key"]]
    bear = G["bear"]
    pool = G["F"][cfg["what"][0][1]]
    cash, pos, curve, tr, sell, busy = 1e5, {}, [], [], set(), 0.0

    def close(k, px, t):
        nonlocal cash
        q, inn, a, _ = pos.pop(k)
        sell.discard(k)
        cash += q * px * (1 - cost)
        tr.append(px * (1 - cost) / (inn * (1 + cost)) - 1)
    for t in range(t0, t1 + 1):
        for k in list(sell):
            if M["o"][k, t] > 0:
                close(k, M["o"][k, t], t)
        eq = cash + sum(p[0] * ff[k, t - 1] for k, p in pos.items())
        if not cfg["market"] or G["mkt"][t - 1]:
            c = np.where(sig[:, t - 1])[0]
            if cfg.get("control") and len(c):                       # as many buys, but any stock that passes the filter
                everyone = np.where(pool[:, t - 1])[0]
                c = rnd.choice(everyone, min(len(c), len(everyone)), replace=False)
            c = c[rnd.random(len(c)) >= 0.2]
            key = {"volume": M["volx"], "strength": G["r126"]}[cfg["order"]][c, t - 1]
            for k in c[np.argsort(-np.nan_to_num(key))]:
                o = M["o"][k, t]
                if len(pos) >= cfg["slots"]:
                    break
                if k in pos or not o > 0:
                    continue
                q = int(min(eq / cfg["slots"], cash / (1 + cost)) / o)
                if q * o < 0.03 * eq:
                    continue
                cash -= q * o * (1 + cost)
                pos[k] = (q, o, t, o - cfg["stop"] * M["atr"][k, t - 1] if cfg["stop"] else 0)
        for k in list(pos):
            q, inn, a, stop = pos[k]
            if not M["c"][k, t] > 0:
                continue
            if stop and M["l"][k, t] <= stop:
                close(k, min(stop, M["o"][k, t]) if t > a else stop, t)
            elif t - a + 1 >= cfg["hold"] or (cfg.get("bear") and bear[k, t]):
                sell.add(k)
        val = sum(p[0] * ff[k, t] for k, p in pos.items())
        busy += val / (cash + val)
        curve.append(cash + val)
    v = np.array(curve)
    return dict(ret=round(100 * (v[-1] / 1e5 - 1), 1), drop=round(100 * float((1 - v / np.maximum.accumulate(v)).max()), 1), trades=len(tr),
                win=round(100 * float(np.mean(np.array(tr) > 0))) if tr else 0, avg=round(100 * float(np.mean(tr)), 2) if tr else 0, invested=round(100 * busy / len(v)))


def job(a):
    return a[0], a[2], bot(a[1], a[2], a[3])


def yard(p):
    a, b = span(p)
    n = G["nc"][a - 1:b + 1]
    c = G["M"]["c"]
    v = [1.0]
    for t in range(a, b + 1):
        with np.errstate(invalid="ignore"):
            r = c[:, t] / c[:, t - 1] - 1
        r = r[G["ok"][:, t - 1] & ~np.isnan(r)]
        v.append(v[-1] * (1 + r.mean()))
    f = lambda x: dict(ret=round(100 * (x[-1] / x[0] - 1), 1), drop=round(100 * float((1 - x / np.maximum.accumulate(x)).max()), 1))     # noqa: E731
    return {"NIFTY 50": f(n), "Whole list": f(np.array(v))}


def main(path, out, workers=4):
    load_all(path, int(workers))
    S = {p: {f"{q} | {f}": line(G["P"][q] & m, p) for q in BULL + BEAR for f, m in G["F"].items()} for p in PERIODS}
    anyb = np.logical_or.reduce([G["P"][q] for q in BULL])
    allb = np.logical_or.reduce([G["P"][q] for q in BEAR])
    for p in PERIODS:
        S[p]["ALL BULLISH | any"], S[p]["ALL BEARISH | any"] = line(anyb & G["ok"], p), line(allb & G["ok"], p)
        for n, m in (("with a bullish candle", anyb), ("without", ~anyb), ("with a bearish candle", allb)):
            S[p]["JARVIS SIGNALS (R2/R3) | " + n] = line(G["J"] & G["ok"] & m, p)
    pick, tried = [], 0
    for q in BULL:
        for f in FILTERS:
            x = S["2010-17"][f"{q} | {f}"]
            tried += sum(h in x and x[h][3] >= 100 for h in (5, 10, 20))
            hit = [h for h in (5, 10, 20) if h in x and x[h][0] > 0.24 and x[h][1] >= 2.5 and x[h][3] >= 100]
            for h in hit:
                later = [S[p][f"{q} | {f}"].get(h) for p in ("2018-22", "2023-26")]
                pick.append({"pattern": q, "filter": f, "hold": h, "2010-17": x[h], "2018-22": later[0], "2023-26": later[1],
                             "confirmed": all(y and y[0] > 0.24 and y[1] >= 1.65 for y in later)})
    book = [(q, "uptrend + busy") for q in BULL]
    base = dict(what=book, market=50, stop=2.0, hold=10, slots=10, order="volume")
    A = {"Textbook": base, "RS + ADX + candle": dict(base, what=[(q, "strong + trending") for q in BULL], order="strength")}
    if pick:
        w = sorted({(x["pattern"], x["filter"]) for x in pick})
        A["Picked on 2010-17"] = dict(base, what=w, hold=int(np.median([x["hold"] for x in pick])))
    B = {}
    for n, c in list(A.items()):
        for v, d in (("", {}), (", no pattern (control)", {"control": True}), (", double costs", {"cost": 2 * COST_PCT}), (", hold 5", {"hold": 5}), (", hold 20", {"hold": 20}),
                     (", stop 3 ATR", {"stop": 3.0}), (", no stop", {"stop": None}), (", no market filter", {"market": None}),
                     (", sell on bearish candle", {"bear": True}), (", other order", {"order": "strength" if c["order"] == "volume" else "volume"})):
            B[n + v] = dict(c, key=n, **{k: z for k, z in d.items() if k not in c}) if not set(d) & set(c) else {**c, **d, "key": n}
    G["sig"], G["bear"] = {n: signals(c) for n, c in A.items()}, allb
    js = [(n, c, p, s) for p in PERIODS for n, c in B.items() for s in range(1, 31)]
    tab = {p: {} for p in PERIODS}
    with ProcessPoolExecutor(int(workers), mp_context=mp.get_context("fork")) as ex:
        for n, p, r in ex.map(job, js, chunksize=10):
            tab[p].setdefault(n, []).append(r)
    mid = {p: {n: {**{k: round(float(np.median([x[k] for x in v])), 2) for k in v[0]}, "low": round(float(np.percentile([x["ret"] for x in v], 10)), 1),
                   "high": round(float(np.percentile([x["ret"] for x in v], 90)), 1)} for n, v in d.items()} for p, d in tab.items()}
    res = {"last_day": G["days"][-1], "stocks": len(G["names"]), "found": {p: int(sum(v[:, span(p)[0]:span(p)[1] + 1][G["ok"][:, span(p)[0]:span(p)[1] + 1]].sum() for v in G["P"].values())) for p in PERIODS},
           "tried": tried, "picked": pick, "study": S, "bots": mid, "yard": {p: yard(p) for p in PERIODS}}
    with open(out, "w") as f:
        json.dump(res, f, indent=0)


if __name__ == "__main__":
    main(*sys.argv[1:])
