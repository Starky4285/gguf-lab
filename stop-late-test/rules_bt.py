"""Past-data test of three extra rules (31 Dec 2026). Test only: no bot reads this file.

    python rules_bt.py nse.json.gz out.json vision|signals|veronica|veronica2       (needs the `paper-trader` branch on PYTHONPATH)

Written down before the first run.
  1 Vision    sell a holding that falls 15% below its buy price. Done as a stop order, like the other bots' stops: sold at the stop, or
              at the open when the day opens below it; if the stock is locked at its lower limit all day, at the next open it trades.
              The money waits as cash until the next monthly review, which may buy the stock back if it still ranks.
  2 Jarvis,   no buy on the morning after a day on which the stock rose 15% or more (close to close).
    Ultron
  3 Veronica  no buy when the stock ended the day stuck at its lower price limit; the next best score takes the place. NSE's files do not
              hold the limits, so they are worked out: the day's low is 5, 10 or 20% below the last close (to the tick), and the
              close is within 0.5% of that low. (NSE's "close" is the average of the last half hour, so it can sit just above the low.)
  Pass        in BOTH 2018-22 and 2023-26: more return than the bot's rules today, a biggest fall not over 2 points worse, more return also
              with double charges, and better in more than half of the replays; and the neighbouring settings point the same way.
  Replays     Vision ranks on each of the first 18 trading days of the month; Jarvis and Veronica are replayed with a random fifth of their
              signals or picks missing, the same ones with and without the rule. Ultron buys everything, so it has one run.
Second run  (veronica2, added after seeing the first Veronica numbers) the first run could not buy a stock that stayed locked at one price
              the next day. At the LOWER limit there are plenty of sellers, so a buyer does get it, and the live bot would buy it. Leaving
              those out hides the worst cases of rule 3. veronica2 buys them; only stocks locked on the way up are refused.
"""
import gzip
import json
import math
import multiprocessing as mp
import random
import sys
from array import array
from concurrent.futures import ProcessPoolExecutor

import numpy as np

PER = {"2018-22": ("2018-01-01", "2022-12-31"), "2023-26": ("2023-01-01", "9999")}
COST = 0.0012
W, S = {}, {}


def pool(f, js, n=4):
    with ProcessPoolExecutor(n, mp_context=mp.get_context("fork")) as ex:
        return list(ex.map(f, js, chunksize=1))


def mid(x):
    return round(float(np.median(x)), 1)


def fixed(path):
    """mark7_bt's tables, plus highs and lows on the same (consolidation-adjusted) scale."""
    import mark7_bt as m7
    w, log = m7.load(path)
    doc = json.load(gzip.open(path, "rt", encoding="utf-8"))
    ix = {d: i for i, d in enumerate(w["days"])}
    w["l"], w["h"] = np.full_like(w["c"], np.nan), np.full_like(w["c"], np.nan)
    w["v"] = np.full_like(w["c"], np.nan)
    for k, x in enumerate(w["names"]):
        for b in doc["bars"][x]:
            i = ix.get(b[0])
            if i is not None and np.isfinite(w["c"][i, k]):
                f = w["c"][i, k] / b[4]
                w["h"][i, k], w["l"][i, k], w["v"][i, k] = b[2] * f, b[3] * f, b[5] / f
    w["nifty"] = [b for b in doc["nifty"] if b[0] in ix]
    return w, {k: v for k, v in log.items() if k not in ("jumps", "rises_rescaled")}


# -- 1. Vision -------------------------------------------------------------------------------------
def vision(a):
    """engine/vision.py as in mark7_bt.run(bot="vision"), with an optional stop. how: "order" or "close" (sold at the open after a close below)."""
    import mark7_bt as m7
    stop, how, off, cost, part = a
    days, C, O, H, L, FF = W["days"], W["c"], W["o"], W["h"], W["l"], W["ff"]
    T, s0 = len(days), next(i for i, d in enumerate(days) if d >= "2018")
    rd = m7.rank_days(days, "2018-01-01", off)
    cash, pos, sells, buys, curve = 1e5, {}, {}, [], [1e5]
    out, nb, trades = [], [], []
    leave = []                                           # (day, stocks that may stay): when the bot without a stop would have sold

    def sell(k, px, i, why):
        nonlocal cash
        q, p, a0 = pos.pop(k)
        sells.pop(k, None)
        cash += q * px * (1 - cost)
        trades.append((i, k, px / p - 1, why, a0, px))
    for i in range(s0, T):
        fresh = set()
        for k in list(sells):
            if np.isfinite(O[i, k]):
                sell(k, O[i, k], i, sells[k])
        for k, amt in buys:
            p = O[i, k]
            if not np.isfinite(p):
                continue
            q = math.floor(amt / p + 1e-9)
            if q * p * (1 + cost) > cash + 1e-6:
                if not part:
                    continue
                q = math.floor(cash / (1 + cost) / p + 1e-9)
            if q <= 0:
                continue
            cash -= q * p * (1 + cost)
            pos[k] = (q, p, i)
            fresh.add(k)
            nb.append(i)
        buys = []
        for k in list(pos):
            if W["last"][k] < i and W["last"][k] < T - 10:
                sell(k, FF[i, k], i, "gone")
        if stop:
            for k in list(pos):
                lv = pos[k][1] * (1 - stop)
                if not np.isfinite(C[i, k]):
                    continue
                if how == "close":
                    if C[i, k] <= lv:
                        sells[k] = "stop"
                elif L[i, k] <= lv:
                    if H[i, k] == L[i, k] and C[i, k] < FF[i - 1, k]:
                        sells[k] = "stop"
                    else:
                        sell(k, O[i, k] if k not in fresh and O[i, k] < lv else lv, i, "stop")
        eq = cash + sum(q * FF[i, k] for k, (q, _, _) in pos.items())
        curve.append(eq)
        if i in rd:
            on = bool(W["non"][i])
            od = S["od"][i]
            stay = set(od[:20]) if on else set()
            leave.append((i, stay))
            for k in pos:
                if k not in stay:
                    sells.setdefault(k, "review")
            if on:
                amt = 0.98 * eq / 10 / (1 + COST)
                m = sum(k in stay and k not in sells for k in pos)
                for k in od:
                    if m >= 10:
                        break
                    if k in pos or C[i, k] > amt:
                        continue
                    buys.append((k, amt))
                    m += 1
    r = {"curve": np.array(curve), "s0": s0}
    res = {}
    for p, (x, y) in {"2018-22": ("2018", "2023"), "2023-26": ("2023", "2027")}.items():
        res[p] = m7.stats(days, s0, r["curve"], x, y)
        n = lambda z: sum(x <= days[i] < y for i in z)  # noqa: E731
        st = [t for t in trades if t[3] == "stop" and x <= days[t[0]] < y]
        res[p] |= {"buys": n(nb), "sells": n([t[0] for t in trades]), "stops": len(st), "worst_trade": round(100 * min(t[2] for t in trades if x <= days[t[0]] < y), 1)}
        if st:
            res[p]["after"] = after(st, leave)
    res["years"] = {y: m7.stats(days, s0, r["curve"], y, str(int(y) + 1))["ret"] for y in map(str, range(2018, 2027))}
    return a, res


def after(st, leave):
    """What the sold stocks did next, against the price they were sold at."""
    FF, O, T = W["ff"], W["o"], len(W["days"])
    rows = []
    for i, k, _, _, a0, px in st:
        ex = next((j for j, stay in leave if j >= i and k not in stay), None)
        if ex is None or ex + 1 >= T:
            held = FF[-1, k]
        else:
            held = O[ex + 1, k] if np.isfinite(O[ex + 1, k]) else FF[ex + 1, k]
        buy = O[a0, k]
        g = lambda n: (FF[i + 1:i + 1 + n, k].max(), FF[min(i + n, T - 1), k]) if i + n < T else (np.nan, np.nan)      # noqa: E731
        (m20, e20), (m60, e60) = g(20), g(60)
        rows.append([held / px - 1, m20 / px - 1, e20 / px - 1, m60 / px - 1, e60 / px - 1, m60 / buy - 1])
    z = np.array(rows, float)
    ok = np.isfinite(z[:, 4])
    pct = lambda m, d: round(100 * float(m.sum()) / max(int(d), 1))      # noqa: E731
    return {"n": len(z), "n60": int(ok.sum()), "kept_until_review_better_pct": pct(z[:, 0] > 0, len(z)), "kept_until_review_avg": round(100 * float(z[:, 0].mean()), 1),
            "closed_above_sale_within_20_pct": pct(z[:, 1] > 0, np.isfinite(z[:, 1]).sum()), "above_sale_after_20_pct": pct(z[:, 2] > 0, np.isfinite(z[:, 2]).sum()),
            "closed_above_sale_within_60_pct": pct(z[ok, 3] > 0, ok.sum()), "above_sale_after_60_pct": pct(z[ok, 4] > 0, ok.sum()), "avg_after_60": round(100 * float(z[ok, 4].mean()), 1) if ok.any() else None,
            "back_above_buy_price_within_60_pct": pct(z[ok, 5] > 0, ok.sum())}


def main_vision(path):
    import mark7_bt as m7
    w, log = fixed(path)
    W.update(w)
    S["od"] = {i: m7.order(W, i, "vision", "all")[:400] for off in range(18) for i in m7.rank_days(W["days"], "2018-01-01", off)}
    ref = m7.run(W, "vision")
    stops = [None, .10, .12, .15, .20, .25, .30]
    js = [(s, "order", o, COST, False) for s in stops for o in range(18)] + [(s, "close", o, COST, False) for s in (.10, .15, .20) for o in range(18)]
    js += [(s, "order", o, 2 * COST, False) for s in (None, .15) for o in range(18)] + [(s, "order", o, COST, True) for s in (None, .15) for o in range(18)]
    R = dict(pool(vision, js))
    base = R[(None, "order", 0, COST, False)]
    out = {"data": log, "same_as_mark7_test": [[m7.stats(W["days"], ref["s0"], ref["curve"], *m7.PER[p])["ret"], base[p]["ret"]] for p in PER], "rows": {}}
    for s, how, _, c, part in dict.fromkeys((a[0], a[1], 0, a[3], a[4]) for a in js):
        g = [R[(s, how, o, c, part)] for o in range(18)]
        b = [R[(None, "order", o, c, part)] for o in range(18)]
        nm = f"stop {s} {how}, cost x{round(c / COST)}{', buys what cash allows' if part else ''}"
        out["rows"][nm] = {"first_day": g[0], **{p: {"middle_ret": mid([x[p]["ret"] for x in g]), "middle_fall": mid([x[p]["fall"] for x in g]), "worst_fall": max(x[p]["fall"] for x in g),
                           "better_in": sum(x[p]["ret"] > y[p]["ret"] for x, y in zip(g, b)), "smaller_fall_in": sum(x[p]["fall"] < y[p]["fall"] for x, y in zip(g, b)),
                           "rets": [x[p]["ret"] for x in g], "stops_avg": round(np.mean([x[p]["stops"] for x in g]), 1),
                           "after_all_days": {k: round(float(np.average([x[p]["after"][k] for x in g if "after" in x[p]], weights=[x[p]["after"]["n60"] for x in g if "after" in x[p]])), 1) for k in next(x[p]["after"] for x in g if "after" in x[p])} if any("after" in x[p] for x in g) else None} for p in PER}}
    return out


# -- 2. Jarvis and Ultron --------------------------------------------------------------------------
def prep(k):
    """Signals of one stock on days it is liquid enough, and the few series an account needs (engine/lineup_bt.prepare)."""
    from engine.backtest import Series
    ii = np.flatnonzero(np.isfinite(W["c"][:, k]) & np.array(S["late"]))
    if len(ii) < 210 or np.nanmax(W["turn"][ii, k], initial=0) < 25e7:
        return k, None
    b = [[W["days"][i], *(float(W[z][i, k]) for z in "ohlcv")] for i in ii]
    s = Series(k, b)
    sig = {}
    for j in range(205, len(ii)):
        i = ii[j]
        if W["turn"][i, k] >= 25e7 and W["raw"][i, k] >= 50 and s.atr[j]:
            rs = s.rules(j)
            if rs:
                sig[int(i)] = (rs, s.atr[j], s.volx[j] or 0, s.c[j] / s.c[j - 126] - 1, s.c[j] / s.c[j - 1] - 1)
    nn = lambda x: array("d", [np.nan if z is None else z for z in x])      # noqa: E731
    return k, (sig, nn(s.e20), {int(i): j for j, i in enumerate(ii)})


RO = {"R1": 0, "R2": 1, "R3": 2}


def signals(a):
    """engine/lineup_bt.account with today's rules, plus the "rose too much yesterday" rule. Ultron: Rs 20,000 a signal, no limit on money."""
    bot, jump, period, seed, cost, lock = a
    ult, rnd = bot == "Ultron", random.Random(seed)
    rules, days = ("R1", "R2", "R3") if ult else ("R2", "R3"), W["days"]
    O, L, H, C, FF, N = W["o"], W["l"], W["h"], W["c"], W["ff"], S["st"]
    t = [i for i, d in enumerate(days) if PER[period][0] <= d <= PER[period][1]]
    cash, pos, sells, trades, curve, eq, used = 0.0 if ult else 1e5, {}, {}, [], [], 1e5, 0.0
    skipped = []

    def cands(i):
        z = []
        if W["nc"][i] <= S["n50"][i]:
            return z
        for k, (rs, atr, vx, st, r) in S["by"].get(i, ()):
            rs = [x for x in rs if x in rules]
            if not rs or (seed and rnd.random() < 0.2):
                continue
            rule = min(rs, key=RO.get)
            z.append(((RO[rule], -vx) if ult else (-st,), k, rule, atr, r))
        return sorted(z)

    def close(k, px, i, why):
        nonlocal cash
        q, p, a0, _, rule, r = pos.pop(k)
        sells.pop(k, None)
        cash += q * px * (1 - cost)
        trades.append((px * (1 - cost) / (p * (1 + cost)) - 1, r, rule, why, q * px * (1 - cost) - q * p * (1 + cost)))
    buys = cands(t[0] - 1)
    for i in t:
        for k in list(sells):
            if np.isfinite(O[i, k]):
                close(k, O[i, k], i, sells[k])
        for _, k, rule, atr, r in buys:
            if k in pos or not np.isfinite(O[i, k]) or (not ult and len(pos) >= 10):
                continue
            if jump and r >= jump:
                skipped.append(k)
                continue
            if lock and H[i, k] == L[i, k]:
                continue
            o = O[i, k]
            amt = 2e4 if ult else min(1e4, cash / (1 + cost))
            if not ult and amt < 0.03 * eq:
                continue
            q = int(amt / o)
            if q <= 0:
                continue
            cash -= q * o * (1 + cost)
            pos[k] = [q, o, i, o - 2 * atr, rule, r]
        used = max(used, -cash)
        for k in list(pos):
            if not np.isfinite(C[i, k]):
                if W["last"][k] < i and W["last"][k] < len(days) - 10:      # stopped trading for good
                    close(k, FF[i, k], i, "gone")
                continue
            q, o, a0, sp, _, _ = pos[k]
            if i > a0 and O[i, k] < sp:
                close(k, O[i, k], i, "stop")
                continue
            if L[i, k] <= sp:
                close(k, sp, i, "stop")
                continue
            _, e20, ix = N[k]
            n = ix[i] - ix[a0]
            if n >= 20:
                sells[k] = "time"
            elif n >= 3 and C[i, k] < e20[ix[i]]:
                sells[k] = "20-day average"
        eq = cash + sum(p[0] * FF[i, k] for k, p in pos.items())
        curve.append(eq)
        buys = cands(i)
    for k in list(pos):
        close(k, FF[t[-1], k], t[-1], "open")
    v = np.array(curve)
    base = used if ult else 1e5
    v = v + base if ult else v
    v = np.append(base, v)
    x = np.array([z[0] for z in trades])
    big = np.array([z[1] >= 0.15 for z in trades])
    f = lambda m: [int(m.sum()), round(100 * float(x[m].mean()), 2), round(100 * float((x[m] > 0).mean())), round(100 * float(np.median(x[m])), 2)] if m.any() else [0]      # noqa: E731
    r = {"ret": round(100 * float(v[-1] / v[0] - 1), 1), "fall": round(100 * float((1 - v / np.maximum.accumulate(v)).max()), 1), "trades": len(x), "avg": round(100 * float(x.mean()), 2), "win": round(100 * float((x > 0).mean()), 1),
         "profit": round(sum(z[4] for z in trades)), "most_money_used": round(used), "skipped": len(skipped)}
    if not jump:
        jr = np.array([z[1] for z in trades])
        ru = np.array([z[2] for z in trades])
        r["by_rise"] = {f"{lo:.0%} to {hi:.0%}": f((jr >= lo) & (jr < hi)) for lo, hi in ((-1, .02), (.02, .05), (.05, .08), (.08, .1), (.1, .12), (.12, .15), (.15, .1995), (.1995, 9))}
        r["after_15"], r["others"] = f(big), f(~big)
        r["after_15_by_rule"] = {q: f(big & (ru == q)) for q in RO}
        if big.any() and (~big).any():
            s1, s2 = x[big], x[~big]
            r["t_diff"] = round(float((s1.mean() - s2.mean()) / math.sqrt(s1.var() / len(s1) + s2.var() / len(s2))), 1)
    return a, r


def main_signals(path):
    from engine.indicators import ema
    w, log = fixed(path)
    W.update(w)
    S["late"] = [d >= "2016" for d in W["days"]]
    n50 = ema([float(x) for x in W["nc"]], 50)
    S["n50"] = [9e9 if x is None else x for x in n50]
    with ProcessPoolExecutor(4, mp_context=mp.get_context("fork")) as ex:
        S["st"] = {k: r for k, r in ex.map(prep, range(len(W["names"])), chunksize=20) if r}
    S["by"] = {}
    for k, (sig, _, _) in S["st"].items():
        for i, g in sig.items():
            S["by"].setdefault(i, []).append((k, g))
    J = [None, .08, .10, .12, .15, .18]
    js = [("Ultron", j, p, 0, c, lk) for p in PER for j, c, lk in [(j, COST, False) for j in J] + [(j, 2 * COST, False) for j in (None, .15)] + [(j, COST, True) for j in (None, .15)]]
    js += [("Jarvis", j, p, s, COST, False) for p in PER for j in J for s in range(0, 61)] + [("Jarvis", j, p, s, 2 * COST, False) for p in PER for j in (None, .15) for s in range(0, 61)]
    js += [("Jarvis", j, p, s, COST, True) for p in PER for j in (None, .15) for s in range(0, 61)]
    R = dict(pool(signals, js))
    out = {"data": log, "stocks_with_signals": len(S["st"]), "Ultron": {}, "Jarvis": {}}
    for a, r in R.items():
        if a[0] == "Ultron":
            out["Ultron"].setdefault(f"skip after {a[1]}, cost x{round(a[4] / COST)}{', no buying a locked stock' if a[5] else ''}", {})[a[2]] = r
    for _, j, p, _, c, lk in dict.fromkeys((*a[:3], 0, *a[4:]) for a in js if a[0] == "Jarvis"):
        g, b = ([R[("Jarvis", z, p, s, c, lk)] for s in range(1, 61)] for z in (j, None))
        out["Jarvis"].setdefault(f"skip after {j}, cost x{round(c / COST)}{', no buying a locked stock' if lk else ''}", {})[p] = {
            **{k: mid([x[k] for x in g]) for k in ("ret", "fall", "trades", "win", "skipped")}, "avg": round(float(np.median([x["avg"] for x in g])), 2), "low_high": [min(x["ret"] for x in g), max(x["ret"] for x in g)],
            "better_in": sum(x["ret"] > y["ret"] for x, y in zip(g, b)), "same_in": sum(x["ret"] == y["ret"] for x, y in zip(g, b)), "all_signals": R[("Jarvis", j, p, 0, c, lk)]}
    return out


# -- 3. Veronica -----------------------------------------------------------------------------------
def live_like(nc):
    """nextday_check.account, but a stock locked at its lower limit can be bought (it still cannot be sold)."""
    import inspect
    src, old = inspect.getsource(nc.account), "np.isnan(p) or h[t, k] == l[t, k] or"
    assert src.count(old) == 1
    exec(src.replace(old, "np.isnan(p) or (h[t, k] == l[t, k] and not c[t, k] < c[t - 1, k]) or"), nc.__dict__)


def acc(a):
    from engine import nextday_check as nc
    nm, period, cost = a
    return a, nc.account({**nc.BASE, "score": nm, "cost": cost}, period)


def main_veronica(path, live=False):
    import pandas as pd
    from engine import nextday_bt as nb, nextday_check as nc
    if live:
        live_like(nc)
    G = nb.G
    nb.load(path)
    P, ok = G["px"], G["ok"]
    seen, last = np.zeros_like(ok, int), np.full(len(G["names"]), -999)
    for t in range(len(seen)):
        last = np.where(np.isnan(P["c"][t]), last, t)
        seen[t] = last
    G["seen"] = seen
    sc = {s: np.full(ok.shape, np.nan) for s in (7, 8, 9)}
    js = [("hold 5 from open", y, s) for y in range(G["yr"][-1], 2017, -1) for s in sc]
    for (w, y, s), (_, _, te, p, _) in zip(js, pool(nb.fit, js)):
        sc[s][te] = p
    avg = np.mean(list(sc.values()), 0)
    o, h, l, c, raw = (P[k] for k in ("o", "h", "l", "c", "raw"))       # noqa: E741
    pc = pd.DataFrame(c).ffill().shift(1).values
    dn, tick = l / pc - 1, 0.0006 + 0.05 / raw
    at = lambda x: np.abs(dn + x) <= tick                                # noqa: E731
    near = c <= l * 1.005
    band = {x: at(x) & near for x in (.05, .10, .20)}
    stuck = np.any(list(band.values()), 0)
    stuck &= c < pc
    F = {"main": stuck, "close exactly at the low": stuck & (c <= l * 1.00005), "limit touched, wherever it closed": np.any([at(x) for x in band], 0), "10% and 20% limits only": band[.10] | band[.20],
         "any close 5% or more down near the low": near & (c / pc - 1 <= -.0475), "any fall of 5% or more": c / pc - 1 <= -.0475, "any fall of 10% or more": c / pc - 1 <= -.0975}
    sel = lambda s, m: np.where(m, np.nan, s)                            # noqa: E731
    G["S"] = {"today": avg, **{n: sel(avg, m) for n, m in F.items()}}
    for s, x in sc.items():
        G["S"][f"seed {s}"], G["S"][f"seed {s} +rule"] = x, sel(x, stuck)
    for i in range(1, 31):
        miss = np.random.default_rng(i).random(ok.shape) < 0.2
        G["S"][f"r{i}"] = sel(avg, miss)
        G["S"][f"r{i} +rule"] = sel(avg, miss | stuck)
    js = [(n, p, COST) for p in PER for n in G["S"]] + [(n, p, 2 * COST) for p in PER for n in ("today", "main", *[f"r{i}{z}" for i in range(1, 31) for z in ("", " +rule")])]
    R = dict(pool(acc, js))
    out = {"rows": {}, "replays": {}, "events": {}}
    for (n, p, k), r in R.items():
        if n[0] != "r":
            out["rows"].setdefault(f"{n}, cost x{round(k / COST)}", {})[p] = {z: v for z, v in r.items() if z != "months"}
    for p in PER:
        for k in (COST, 2 * COST):
            g = [(R[(f"r{i}", p, k)], R[(f"r{i} +rule", p, k)]) for i in range(1, 31)]
            out["replays"][f"{p}, cost x{round(k / COST)}"] = {"today": mid([x["ret"] for x, _ in g]), "rule": mid([y["ret"] for _, y in g]), "today_fall": mid([x["drop"] for x, _ in g]), "rule_fall": mid([y["drop"] for _, y in g]),
                                                             "better_in": sum(y["ret"] > x["ret"] for x, y in g), "of": 30}
    # what such stocks did next: bought at the next open, sold at the open 5 sessions later, against that day's average liquid stock
    f5 = np.full(ok.shape, np.nan)
    f5[:-6] = o[6:] / o[1:-5] - 1
    no = np.zeros_like(ok)
    no[:-1] = (h[1:] == l[1:]) & ((c[1:] >= c[:-1]) | (not live))
    f5[no] = np.nan                                                      # locked all day: could not be bought
    f5[np.abs(f5) > 0.6] = np.nan
    f1 = np.full(ok.shape, np.nan)
    f1[:-1] = o[1:] / c[:-1] - 1
    f5 = np.where(ok, f5, np.nan)
    ex = f5 - np.nanmean(f5, 1, keepdims=True)
    z = np.where(ok & np.isfinite(avg), avg, -np.inf)
    top = np.zeros_like(ok)
    np.put_along_axis(top, np.argsort(-z, 1, kind="stable")[:, :5], True, 1)
    top &= np.isfinite(z)
    dd = np.array(G["days"])
    for p, (x, y) in PER.items():
        q = ((dd >= x) & (dd <= y))[:, None] & ok

        def e(m):
            m2 = m & q
            v, u = f5[m2], ex[m2]
            g = np.isfinite(v)
            day = pd.Series(u[g]).groupby(np.nonzero(m2)[0][g]).mean()
            return {"n": int(m2.sum()), "bought": int(g.sum()), "avg5": round(100 * float(v[g].mean()), 2) if g.any() else None, "vs_average_stock": round(100 * float(u[g].mean()), 2) if g.any() else None,
                    "median5": round(100 * float(np.median(v[g])), 2) if g.any() else None, "win": round(100 * float((v[g] > 0.0024).mean())) if g.any() else None, "lost_10_or_more_pct": round(100 * float((v[g] <= -.1).mean())) if g.any() else None,
                    "t_by_day": round(float(day.mean() / (day.std() / len(day) ** .5)), 1) if len(day) > 5 else None, "next_open_gap": round(100 * float(np.nanmean(f1[m2])), 2) if m2.any() else None}
        out["events"][p] = {"all liquid stocks": e(ok), "all stuck at the limit": e(stuck), "stuck, 5% limit": e(band[.05]), "stuck, 10% limit": e(band[.10]), "stuck, 20% limit": e(band[.20]),
                            "her 5 best": e(top), "her 5 best, stuck": e(top & stuck), "her 5 best, not stuck": e(top & ~stuck), "her 5 best, closed exactly at the limit": e(top & F["close exactly at the low"]),
                            "her 5 best, down 5%+ but not stuck": e(top & ~stuck & (c / pc - 1 <= -.0475)),
                            "false alarms check (same test at 4, 6, 9, 11%)": [int((at(b) & near & q).sum()) for b in (.04, .06, .09, .11)]}
    t = np.argwhere(top & stuck & (dd >= "2018")[:, None])
    out["stuck_picks"] = [[dd[i], G["names"][k], round(100 * float(c[i, k] / pc[i, k] - 1), 1), None if np.isnan(f5[i, k]) else round(100 * float(f5[i, k]), 1)] for i, k in t][-60:]
    return out


# -- 4. Which rules keep the bots out of rising stocks (added 31 Dec, after Stark asked) ----------
# Written down before the first run.
#   Risers     a stock that gains 15% or more over 5 sessions, from the next open (one count per stock per 5 sessions), among stocks
#              trading Rs 5 crore a day or more. Each is put in the first box that fits: what stood between it and a buy order.
#   Loosening  each block is taken away on its own and the bots are replayed: Ultron (every signal) and Jarvis (middle of 30 replays).
#   Pass       same marks as above: better in both periods, fall not over 2 points worse, better in more than half of the replays.
V = {"today": {}, "no market filter": {"market": 0}, "market filter on the 200-day line": {"market": 200}, "breakout: no RSI limit": {"cap": False},
     "breakout: any volume above normal": {"vol": 1.0}, "breakout: no trend test": {"trend": False}, "breakout: 20-day high is enough": {"hi": 20},
     "smaller stocks too (Rs 5 crore a day, Rs 20)": {"turn": 5e7, "price": 20}, "all of these together": {"market": 0, "cap": False, "vol": 1.0, "trend": False, "hi": 20, "turn": 5e7, "price": 20},
     "today's NIFTY 500 and watchlist only": {"list": "in"}, "only stocks outside today's lists": {"list": "out"}}
JV = {"20 places of Rs 5,000": {"slots": 20, "amt": 5e3}, "30 places of Rs 3,333": {"slots": 30, "amt": 1e5 / 30}}
BOXES = ["too small or too cheap for the bots' list", "buy signal the evening before", "signal, but the market filter stopped it", "signal in the 10 sessions before (likely held already)",
         "new 55-day high, volume too low", "new 55-day high, RSI 80 or more", "new 55-day high, trend test failed", "only a 20-day high", "no new high: above its 200-day line", "no new high: below its 200-day line"]


def prep2(k):
    from engine.backtest import Series
    ii = np.flatnonzero(np.isfinite(W["c"][:, k]) & np.array(S["late"]))
    if len(ii) < 215:
        return k, None, None
    b = [[W["days"][i], *(float(W[z][i, k]) for z in "ohlcv")] for i in ii]
    s = Series(k, b)
    c, o, n = s.c, s.o, len(ii)
    sig, ev, fired, last = {}, [], {}, -99
    for j in range(205, n):
        i = int(ii[j])
        tu, raw = W["turn"][i, k], W["raw"][i, k]
        if not (tu >= 5e7 and raw >= 20 and s.atr[j]):
            continue
        rs, vx = s.rules(j), s.volx[j] or 0
        ok = s.e20[j] is not None and s.e50[j] is not None and s.rsi[j] is not None
        h55, h20 = ok and c[j] > max(c[j - 55:j]), ok and c[j] > max(c[j - 20:j])
        tr, cap = ok and s.e20[j] > s.e50[j], ok and s.rsi[j] < 80
        big = tu >= 25e7 and raw >= 50
        if rs and big:
            fired[j] = True
        if rs or (h20 and vx >= 1.0):
            sig[i] = ([r for r in rs if r != "R2"], s.atr[j], vx, c[j] / c[j - 126] - 1, c[j] / c[j - 1] - 1, (h55, h20, tr, cap), float(tu), float(raw))
        if j + 5 < n and j - last >= 5 and W["days"][i] >= "2018" and c[j + 5] / o[j + 1] - 1 >= 0.15 and ii[j + 5] - i <= 8:
            last = j
            mk = W["nc"][i] > S["n50"][i]
            if not big:
                box = 0
            elif rs:
                box = 1 if mk else 2
            elif any(fired.get(x) for x in range(j - 10, j)):
                box = 3
            elif h55:
                box = 4 if vx < 1.5 else 5 if not cap else 6
            elif h20 and vx >= 1.5:
                box = 7
            else:
                box = 8 if s.e200[j] and c[j] > s.e200[j] else 9
            tot = c[j + 5] / c[j] - 1
            ev.append((W["days"][i][:4], box, bool(W["today"][k]), (o[j + 1] / c[j] - 1) / tot, (c[j + 1] / c[j] - 1) / tot, c[j + 5] / o[j + 1] - 1))
    nn = lambda x: array("d", [np.nan if z is None else z for z in x])      # noqa: E731
    return k, (sig, nn(s.e20), {int(i): j for j, i in enumerate(ii)}), ev


def blocks(a):
    """signals() with the blocks switchable."""
    bot, name, period, seed = a
    cfg = {"market": 50, "cap": True, "vol": 1.5, "trend": True, "hi": 55, "turn": 25e7, "price": 50, "list": None, "slots": 10, "amt": 1e4, **V.get(name, {}), **JV.get(name, {})}
    ult, rnd, cost = bot == "Ultron", random.Random(seed), COST
    rules, days = ("R1", "R2", "R3") if ult else ("R2", "R3"), W["days"]
    O, L, C, FF, N = W["o"], W["l"], W["c"], W["ff"], S["st"]
    t = [i for i, d in enumerate(days) if PER[period][0] <= d <= PER[period][1]]
    cash, pos, sells, trades, curve, eq, used = 0.0 if ult else 1e5, {}, {}, [], [], 1e5, 0.0
    line = {0: None, 50: S["n50"], 200: S["n200"]}[cfg["market"]]

    def cands(i):
        z = []
        if line is not None and W["nc"][i] <= line[i]:
            return z
        for k, (rs, atr, vx, st, r, (h55, h20, tr, cap), tu, raw) in S["by"].get(i, ()):
            if tu < cfg["turn"] or raw < cfg["price"] or (cfg["list"] and bool(W["today"][k]) != (cfg["list"] == "in")):
                continue
            rs = list(rs)
            if (h55 if cfg["hi"] == 55 else h20) and vx >= cfg["vol"] and (tr or not cfg["trend"]) and (cap or not cfg["cap"]):
                rs.append("R2")
            rs = [x for x in rs if x in rules]
            if not rs or (seed and rnd.random() < 0.2):
                continue
            rule = min(rs, key=RO.get)
            z.append(((RO[rule], -vx) if ult else (-st,), k, rule, atr))
        return sorted(z)

    def close(k, px, i):
        nonlocal cash
        q, p, a0, _ = pos.pop(k)
        sells.pop(k, None)
        cash += q * px * (1 - cost)
        trades.append(px * (1 - cost) / (p * (1 + cost)) - 1)
    buys = cands(t[0] - 1)
    for i in t:
        for k in list(sells):
            if np.isfinite(O[i, k]):
                close(k, O[i, k], i)
        for _, k, rule, atr in buys:
            if k in pos or not np.isfinite(O[i, k]) or (not ult and len(pos) >= cfg["slots"]):
                continue
            o = O[i, k]
            amt = 2e4 if ult else min(cfg["amt"], cash / (1 + cost))
            if not ult and amt < 0.3 * cfg["amt"]:
                continue
            q = int(amt / o)
            if q <= 0:
                continue
            cash -= q * o * (1 + cost)
            pos[k] = [q, o, i, o - 2 * atr]
        used = max(used, -cash)
        for k in list(pos):
            if not np.isfinite(C[i, k]):
                if W["last"][k] < i and W["last"][k] < len(days) - 10:
                    close(k, FF[i, k], i)
                continue
            q, o, a0, sp = pos[k]
            if i > a0 and O[i, k] < sp:
                close(k, O[i, k], i)
                continue
            if L[i, k] <= sp:
                close(k, sp, i)
                continue
            _, e20, ix = N[k]
            n = ix[i] - ix[a0]
            if n >= 20 or (n >= 3 and C[i, k] < e20[ix[i]]):
                sells[k] = 1
        eq = cash + sum(p[0] * FF[i, k] for k, p in pos.items())
        curve.append(eq)
        buys = cands(i)
    for k in list(pos):
        close(k, FF[t[-1], k], t[-1])
    base = used if ult else 1e5
    v = np.append(base, np.array(curve) + (base if ult else 0))
    x = np.array(trades)
    return a, {"ret": round(100 * float(v[-1] / v[0] - 1), 1), "fall": round(100 * float((1 - v / np.maximum.accumulate(v)).max()), 1), "trades": len(x), "avg": round(100 * float(x.mean()), 2) if len(x) else None,
               "avg_double_charges": round(100 * float(x.mean()) - 100 * 2 * COST, 2) if len(x) else None, "win": round(100 * float((x > 0).mean()), 1) if len(x) else None, "profit": round(float(v[-1] - v[0])), "most_money_used": round(used)}


def main_blocks(path):
    from engine.indicators import ema
    w, log = fixed(path)
    W.update(w)
    S["late"] = [d >= "2016" for d in W["days"]]
    nc = [float(x) for x in W["nc"]]
    S["n50"], S["n200"] = ([9e9 if x is None else x for x in ema(nc, n)] for n in (50, 200))
    S["st"], S["by"], ev = {}, {}, []
    with ProcessPoolExecutor(4, mp_context=mp.get_context("fork")) as ex:
        for k, r, e in ex.map(prep2, range(len(W["names"])), chunksize=20):
            if r:
                S["st"][k] = r
                ev += e
    for k, (sig, _, _) in S["st"].items():
        for i, g in sig.items():
            S["by"].setdefault(i, []).append((k, g))
    out = {"risers": {}, "Ultron": {}, "Jarvis": {}}
    for p, (a, b) in {"2018-22": ("2018", "2023"), "2023-26": ("2023", "2027"), "2026": ("2026", "2027")}.items():
        e = [x for x in ev if a <= x[0] < b]
        n = max(len(e), 1)
        out["risers"][p] = {"count": len(e), "boxes_pct": {BOXES[j]: round(100 * sum(x[1] == j for x in e) / n, 1) for j in range(len(BOXES))},
                            "outside_todays_lists_pct": round(100 * sum(not x[2] for x in e) / n, 1), "outside_todays_lists_but_big_enough_pct": round(100 * sum(not x[2] and x[1] != 0 for x in e) / n, 1),
                            "share_of_rise_gone_at_first_open_pct": round(100 * float(np.median([x[3] for x in e])), 1) if e else None, "share_of_rise_on_first_day_pct": round(100 * float(np.median([x[4] for x in e])), 1) if e else None,
                            "avg_gain_from_next_open": round(100 * float(np.mean([x[5] for x in e])), 1) if e else None}
    js = [("Ultron", n, p, 0) for p in PER for n in V] + [("Jarvis", n, p, s) for p in PER for n in [*V, *JV] for s in range(31)]
    R = dict(pool(blocks, js))
    for (bot, n, p, s), r in R.items():
        if bot == "Ultron":
            out["Ultron"].setdefault(n, {})[p] = r
    for n in [*V, *JV]:
        for p in PER:
            g, b = ([R[("Jarvis", z, p, s)] for s in range(1, 31)] for z in (n, "today"))
            out["Jarvis"].setdefault(n, {})[p] = {**{k: mid([x[k] for x in g]) for k in ("ret", "fall", "trades", "win")}, "avg": round(float(np.median([x["avg"] for x in g])), 2), "low_high": [min(x["ret"] for x in g), max(x["ret"] for x in g)],
                                                 "better_in": sum(x["ret"] > y["ret"] for x, y in zip(g, b)), "all_signals": R[("Jarvis", n, p, 0)]["ret"]}
    return out


if __name__ == "__main__":
    path, dst, what = sys.argv[1:4]
    res = {"vision": main_vision, "signals": main_signals, "veronica": main_veronica, "veronica2": lambda p: main_veronica(p, True), "blocks": main_blocks}[what](path)
    json.dump(res, open(dst, "w"), indent=1, default=lambda x: x.item() if hasattr(x, "item") else str(x))
