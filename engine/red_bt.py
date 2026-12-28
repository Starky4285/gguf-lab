"""Past-data test of 28 Dec 2026: "why are the bots in the red, and would other rules help?" Test only: no bot reads it.

    python -m engine.red_bt candles.json.gz red-test/result.json [replays] [workers]

Two questions, both on the live stock list:
1. How often would the live rules of Jarvis and Vision have been below zero after 5, 7, 21... sessions, whatever the start day,
   and how often do three trades in a row lose?
2. Do three ideas that come from this month's losing trades help: a wider stop-loss, no buy when the stock opens well below
   the signal's close, no buy when the signal day itself was a very big jump? For Ultron also: no R1 buys.
Pass mark, fixed before the first run: the middle replay beats the live rules in both periods, its biggest drop is not
more than 2 points worse in either, and the neighbouring settings point the same way.
"""
import json
import statistics
import sys
from concurrent.futures import ProcessPoolExecutor

from . import lineup_bt as lb

J, U = lb.JARVIS_LIVE, lb.JARVIS_NOW
CHANGES = {"live rules": {}, "stop 1.5": {"stop": 1.5}, "stop 2.5": {"stop": 2.5}, "stop 3": {"stop": 3.0}, "stop 4": {"stop": 4.0}, "stop 6": {"stop": 6.0},
           "floor 1%": {"floor": 0.01}, "floor 2%": {"floor": 0.02}, "floor 3%": {"floor": 0.03}, "floor 5%": {"floor": 0.05},
           "jump 8%": {"max_jump": 0.08}, "jump 10%": {"max_jump": 0.10}, "jump 12%": {"max_jump": 0.12}, "jump 15%": {"max_jump": 0.15}}
SPANS = (5, 7, 21, 63, 125, 250)


def windows(curve):
    """Share of start days after which the account was lower than at the start, and the middle and worst result."""
    v, out = [x for _, x in curve], {}
    for n in SPANS:
        r = sorted(b / a - 1 for a, b in zip(v, v[n:]))
        out[n] = [round(100 * sum(x < 0 for x in r) / len(r)), round(100 * statistics.median(r), 2), round(100 * r[len(r) // 20], 2)]
    return out


def job(a):
    bot, name, period, seed = a
    if bot == "Vision":
        days = [d for d in lb.W["N"].d if lb.PERIODS[period][0] <= d <= lb.PERIODS[period][1]]
        curve, _ = lb.momentum_account(lb.W["S"], days, lambda d: lb.W["mkt"][200].get(d, False))
        return a, {"windows": windows(curve)}
    if bot == "NIFTY":
        N, (lo, hi) = lb.W["N"], lb.PERIODS[period]
        return a, {"windows": windows([(d, c) for d, c in zip(N.d, N.c) if lo <= d <= hi])}
    cfg = dict(J if bot == "Jarvis" else U, **CHANGES.get(name, {}))
    if name == "no R1":
        cfg["rules"] = ("R2", "R3")
    if bot == "Ultron":
        r = lb.account(cfg, period, unlimited=True)
        s = lb.summary(r)
        t = sorted(r["trades"], key=lambda x: x["out"])
        s["three_losses_pct"] = round(100 * sum(all(x["ret"] < 0 for x in t[i:i + 3]) for i in range(len(t) - 2)) / (len(t) - 2))
        s["fast_stop_pct"] = round(100 * sum(x["why"] == "stop" and x["days"] <= 2 for x in t) / len(t), 1)
        early = [x for x in t if x["days"] <= 7]         # what a young account has seen closed by its first week or so
        s["closed_by_7"] = [round(100 * len(early) / len(t)), round(100 * sum(x["ret"] > 0 for x in early) / len(early)),
                            round(100 * statistics.fmean(x["ret"] for x in early), 2)]
        return a, s
    r = lb.account(dict(cfg, miss=0.2), period, seed)
    s = lb.summary(r)
    if name == "live rules":
        s["windows"] = windows(r["curve"])
    return a, s


def main(path, out, seeds=30, workers=4):
    jobs = [(b, "live rules", p, 0) for p in lb.PERIODS for b in ("Vision", "NIFTY")]
    jobs += [("Ultron", n, p, 0) for p in lb.PERIODS for n in list(CHANGES) + ["no R1"]]
    jobs += [("Jarvis", n, p, k) for p in lb.PERIODS for n in CHANGES for k in range(1, int(seeds) + 1)]
    with ProcessPoolExecutor(int(workers), initializer=lb.init, initargs=(path, "live")) as ex:
        rows = list(ex.map(job, jobs, chunksize=4))
    res = {"replays": int(seeds), "bots": {}}
    mid = statistics.median
    for (bot, name, period, seed), s in rows:
        if bot != "Jarvis":
            res["bots"].setdefault(bot, {}).setdefault(name, {})[period] = s
    base = {(p, k): s["total_pct"] for (b, n, p, k), s in rows if b == "Jarvis" and n == "live rules"}
    for n in CHANGES:
        for p in lb.PERIODS:
            g = [(k, s) for (b, m, q, k), s in rows if b == "Jarvis" and m == n and q == p]
            x = {"total_pct": round(mid(s["total_pct"] for _, s in g), 1), "max_drop_pct": round(mid(s["max_drop_pct"] for _, s in g), 1),
                 "win_pct": round(mid(s["win_pct"] for _, s in g), 1), "low_high": [min(s["total_pct"] for _, s in g), max(s["total_pct"] for _, s in g)],
                 "better_in": sum(s["total_pct"] > base[p, k] for k, s in g)}
            if n == "live rules":
                x["windows"] = {w: [round(mid(s["windows"][w][i] for _, s in g), 2) for i in range(3)] for w in SPANS}
            res["bots"].setdefault("Jarvis", {}).setdefault(n, {})[p] = x
    with open(out, "w", encoding="utf-8") as f:
        json.dump(res, f, indent=1)


if __name__ == "__main__":
    main(*sys.argv[1:])
