"""Stress test of the one kind of pick that passed engine/nextday_bt.py: the model that chooses stocks for the next 5 sessions.
Test only: no bot reads this file.

    python -m engine.nextday_check nse.json.gz out.json evening|news|sameday [workers]

Written down before the first run. One Rs 1 lakh account, day by day: the 5 best scores not already held are bought at the next open with 1/25 of
the account each (whole shares), kept 5 sessions and sold at the open after that. Nothing is skipped because of what happened later: a stock that
is not trading or is locked at its lower limit is kept until it can be sold, and one that never trades again counts as lost.
  Base        the average score of three models that differ only in their random seed.
  Pass        in BOTH 2018-22 and 2023-26: beats NIFTY 50, still does with double charges, still does when it buys at that day's close
              instead of the open, beats 9 in 10 accounts that pick at random from equally jumpy stocks, and no single year carries it
              (still beats NIFTY without its best year).
"""
import json
import multiprocessing as mp
import sys
from concurrent.futures import ProcessPoolExecutor

import numpy as np

from .config import COST_PCT
from .nextday_bt import G, PERIODS, fit, load, span

BASE = dict(buy=5, hold=5, slots=25, entry="open", cost=COST_PCT, liquid=0, market=False, random=False, seed=0, score="avg")


def account(cfg, period):
    P, ok, (t0, t1) = G["px"], G["ok"], span(period)
    o, h, l, c, raw = (P[k] for k in ("o", "h", "l", "c", "raw"))       # noqa: E741
    S = G["S"][cfg["score"]]
    rnd, cost = np.random.default_rng(cfg["seed"]), cfg["cost"]
    cash, pos, curve, tr = 1e5, {}, [1e5], []
    mark = {}
    for t in range(t0, t1 + 1):
        for k in list(pos):                                             # sells
            q, inn, a = pos[k]
            if t - a < cfg["hold"]:
                continue
            if np.isnan(o[t, k]) or (h[t, k] == l[t, k] and c[t, k] < c[t - 1, k]):
                if t - G["seen"][t, k] > 60:                            # has not traded for 60 sessions
                    tr.append((-1.0, t))
                    del pos[k]
                continue
            cash += q * o[t, k] * (1 - cost)
            tr.append((o[t, k] * (1 - cost) / (inn * (1 + cost)) - 1, t))
            del pos[k]
        eq = cash + sum(q * mark[k] for k, (q, _, _) in pos.items())
        s = np.where(ok[t - 1] & (P["turn"][t - 1] >= cfg["liquid"]), S[t - 1], np.nan)
        if cfg["market"] and G["nc"][t - 1] < G["nc"][max(t - 50, 0):t].mean():
            s = np.full_like(s, np.nan)
        z = np.where(np.isfinite(s))[0]
        z = z[np.argsort(-s[z], kind="stable")]
        if cfg["random"]:                                               # as many buys, equally jumpy stocks
            a = G["F"]["rank_atr"][t - 1]
            z = np.array([rnd.choice(np.where(ok[t - 1] & (np.abs(a - a[k]) < 0.05))[0]) for k in z[:3 * cfg["buy"]]], int)
        n, px = 0, o if cfg["entry"] == "open" else c
        for k in z:
            if n >= cfg["buy"] or len(pos) >= cfg["slots"]:
                break
            p = px[t, k]
            if k in pos:
                continue
            n += 1                                                      # an order that cannot fill is a wasted place, not a better pick
            if np.isnan(p) or h[t, k] == l[t, k] or (p >= c[t - 1, k] * 1.045 and (cfg["entry"] == "close" and p >= h[t, k] * 0.9995 or min(abs(p / c[t - 1, k] - 1 - x) for x in (.05, .1, .2)) < .0015)):
                continue
            real = p * raw[t, k] / c[t, k]
            want = min(eq / cfg["slots"], cash / (1 + cost))
            q = int(want / real) * real / p
            if q <= 0:
                continue
            cash -= q * p * (1 + cost)
            pos[k] = (q, p, t)
            mark[k] = p
        for k in pos:
            if not np.isnan(c[t, k]):
                mark[k] = c[t, k]
        curve.append(cash + sum(q * mark[k] for k, (q, _, _) in pos.items()))
    v, x = np.array(curve), np.array([r for r, _ in tr])
    y, days = {}, [G["days"][t0 - 1]] + G["days"][t0:t1 + 1]
    for yy in sorted({d[:4] for d in days[1:]}):
        i = [j for j, d in enumerate(days) if d[:4] == yy and j]
        y[yy] = round(100 * (v[i[-1]] / v[i[0] - 1] - 1), 1)
    return dict(ret=round(100 * (v[-1] / 1e5 - 1), 1), drop=round(100 * float((1 - v / np.maximum.accumulate(v)).max()), 1), trades=len(x), win=round(100 * float((x > 0).mean()), 1),
                avg=round(100 * float(x.mean()), 2), top1pct_share=round(100 * float(np.sort(x)[-max(len(x) // 100, 1):].sum() / x.sum())) if x.sum() > 0 else None,
                lost=int((x <= -0.99).sum()), stuck_open=len(pos), years=y, months=[round(100 * float(m), 2) for m in monthly(v, days)])


def monthly(v, days):
    e = [j for j in range(len(days)) if j == len(days) - 1 or days[j][:7] != days[j + 1][:7]]
    return [v[b] / v[a] - 1 for a, b in zip([0] + e[:-1], e) if b > a]


def job(a):
    return a[0], a[1], account(a[2], a[1])


def main(path, out, kind, workers=4):
    load(path)
    if kind == "sameday":                                # picks of the models that sell the same day, to compare the auction price with the 9:15 price
        js, P = [(w, y) for w in ("open to close", "nw open to close") for y in (2024, 2025, 2026)], {}
        with ProcessPoolExecutor(int(workers), mp_context=mp.get_context("fork")) as ex:
            for (w, y), (_, _, te, p, _) in zip(js, ex.map(fit, js)):
                s = np.full(te.shape, -np.inf)
                s[te] = p
                k = np.argsort(-s, 1)[:, :5]
                P.setdefault(w, {}).update({G["days"][t + 1]: [G["names"][i] for i in k[t]] for t in np.where(te.any(1))[0] if t + 1 < len(k)})
        json.dump(P, open(out, "w"), separators=(",", ":"))
        return
    what = "hold 5 from open" if kind == "evening" else "nw hold 5 from open"
    seen, last = np.zeros_like(G["ok"], int), np.full(len(G["names"]), -999)
    for t in range(len(seen)):
        last = np.where(np.isnan(G["px"]["c"][t]), last, t)
        seen[t] = last
    G["seen"] = seen
    S = {s: np.full(G["ok"].shape, np.nan) for s in (7, 8, 9)}
    js = [(what, y, s) for y in range(G["yr"][-1], 2017, -1) for s in S]
    ctx = mp.get_context("fork")
    with ProcessPoolExecutor(int(workers), mp_context=ctx) as ex:
        for (w, y, s), (_, _, te, p, _) in zip(js, ex.map(fit, js)):
            S[s][te] = p
    G["S"] = {"avg": np.mean(list(S.values()), 0), **{f"seed {s}": x for s, x in S.items()}, "momentum": G["F"]["r126"].astype(float)}
    V = {"Base": {}, "Double charges": {"cost": 2 * COST_PCT}, "Buys at the day's close": {"entry": "close"}, "Seed 7": {"score": "seed 7"}, "Seed 8": {"score": "seed 8"}, "Seed 9": {"score": "seed 9"},
         "3 buys a day": {"buy": 3, "slots": 15}, "2 buys a day": {"buy": 2, "slots": 10}, "10 buys a day": {"buy": 10, "slots": 50}, "Hold 10": {"hold": 10, "slots": 50}, "Hold 3": {"hold": 3, "slots": 15},
         "Turnover Rs 100 crore+": {"liquid": 1e9}, "Buys only when NIFTY is above its 50-day average": {"market": True}, "6-month strongest, same trading": {"score": "momentum"}}
    js = [(n, p, {**BASE, **v}) for p in PERIODS for n, v in V.items()] + [(f"random {i}", p, {**BASE, "random": True, "seed": i}) for p in PERIODS for i in range(1, 41)]
    R = {p: {} for p in PERIODS}
    with ProcessPoolExecutor(int(workers), mp_context=ctx) as ex:
        for n, p, r in ex.map(job, js, chunksize=2):
            R[p][n] = r
    res, passed = {"last_day": G["days"][-1], "nifty": {}, "random": {}, "accounts": {}}, True
    for p in PERIODS:
        a, b = span(p)
        n, d = G["nc"][a - 1:b + 1], G["days"][a - 1:b + 1]
        nif = {"ret": round(100 * (n[-1] / n[0] - 1), 1), "drop": round(100 * float((1 - n / np.maximum.accumulate(n)).max()), 1), "years": {}}
        for y in sorted({x[:4] for x in d[1:]}):
            i = [j for j, x in enumerate(d) if x[:4] == y and j]
            nif["years"][y] = round(100 * (n[i[-1]] / n[i[0] - 1] - 1), 1)
        q = [r["ret"] for k, r in R[p].items() if k.startswith("random")]
        res["nifty"][p], res["random"][p] = nif, {"middle": round(float(np.median(q)), 1), "best_tenth": round(float(np.percentile(q, 90)), 1)}
        A = res["accounts"][p] = {k: r for k, r in R[p].items() if not k.startswith("random")}
        B = A["Base"]
        g = {y: (1 + B["years"][y] / 100) / (1 + nif["years"][y] / 100) for y in B["years"]}
        rest = float(np.prod(list(g.values())) / max(g.values()))
        res.setdefault("checks", {})[p] = c = {"beats NIFTY": B["ret"] > nif["ret"], "double charges": A["Double charges"]["ret"] > nif["ret"], "buys at close": A["Buys at the day's close"]["ret"] > nif["ret"],
                                               "beats 9 in 10 random": B["ret"] > res["random"][p]["best_tenth"], "without best year": rest > 1}
        passed &= all(c.values())
    res["passed"] = bool(passed)
    print(json.dumps({k: v for k, v in res.items() if k != "accounts"}, indent=0, default=bool))
    k = np.argsort(-np.where(G["ok"] & np.isfinite(G["S"]["avg"]), G["S"]["avg"], -np.inf), 1)[:, :5]
    res["picks_since_2024"] = {G["days"][t + 1]: [G["names"][i] for i in k[t]] for t in range(len(k) - 1) if G["days"][t] >= "2024"}
    res["next_picks"] = [G["names"][i] for i in k[-1]]
    json.dump(res, open(out, "w"), indent=0, default=bool)


if __name__ == "__main__":
    main(*sys.argv[1:])
