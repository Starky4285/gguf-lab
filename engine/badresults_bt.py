"""Past-data test: should the bots skip a stock that fell on its results? (28 Dec 2026.) Test only: no bot reads this.

    python -m engine.badresults_bt candles.json.gz gap-test/filings.json.gz out.json

The check: no new buy for N sessions after a stock lost X% or more against NIFTY on its results (engine/gap_bt.py has the
timing). Holdings are left alone. Each replay with the check is paired with the same replay without it.

Pass marks, written before the first run. For each bot, in BOTH periods, with 5% and 20 sessions:
  Jarvis, Ultron*, Vision   the middle result is better with the check, and it wins at least 60% of the pairs that differ;
                            and most nearby settings (3%, 8%, 10, 40, 60 sessions) are better too.
  * Ultron buys everything, so its pairs are not replays: the buys the check would block must do worse than the rest.
"""
import json
import multiprocessing as mp
import statistics as st
import sys
from bisect import bisect_right
from concurrent.futures import ProcessPoolExecutor

import numpy as np

from . import gap_bt as gb
from . import lineup_bt as lb

PERIODS = ("2018-22", "2023-26")
NAME = {"2018-22": "before", "2023-26": "last4"}            # the same periods in engine/lineup_bt.py
JARVIS = dict(lb.JARVIS_NOW, rules=("R2", "R3"), order="strength")
ULTRON = lb.JARVIS_NOW
VISION = dict(kind="vision", top=10, keep=20, market=200)
CHECKS = [None, (.05, 20), (.03, 20), (.08, 20), (.05, 10), (.05, 40), (.05, 60)]
SEEDS = 100
BAD = {}                                                    # symbol -> [(session, jump)]
plain = lb.candidates


def blocked(sym, t, check):
    ev = BAD.get(sym, ())
    i = bisect_right(ev, (t, 9.0)) - 1
    while i >= 0 and ev[i][0] > t - check[1]:
        if ev[i][1] <= -check[0]:
            return True
        i -= 1
    return False


def candidates(d, cfg, rnd):
    out = plain(d, cfg, rnd)
    return [x for x in out if not blocked(x[1], gb.G["ix"][d], cfg["bad"])] if cfg.get("bad") else out


lb.candidates = candidates


def job(a):
    bot, check, period, seed = a
    if bot == "Vision":
        s, _ = gb.rotate(dict(VISION, bad=check), period, seed)
    else:
        r = lb.account(dict(JARVIS, bad=check, miss=0.2 if seed else 0), NAME[period], seed)
        s = lb.summary(r)
    return bot, check, period, seed, s["total_pct"], s["max_drop_pct"]


def ultron(check, period):
    """Every buy Ultron would make, split into those the check blocks and the rest."""
    t = lb.account(ULTRON, NAME[period], 0, unlimited=True)["trades"]
    ix = gb.G["ix"]
    out = {}
    for k in (True, False):
        g = [x for x in t if blocked(x["sym"], ix[x["in"]] - 1, check) is k]
        r = [100 * (x["ret"] - x["mkt"]) for x in g]
        out["blocked" if k else "rest"] = {"n": len(g), "avg": round(100 * st.mean(x["ret"] for x in g), 2) if g else None,
                                           "vs_nifty": round(st.mean(r), 2) if g else None, "sd": round(st.pstdev(r), 1) if g else None}
    b, o = out["blocked"], out["rest"]
    if b["n"] > 5:
        out["t"] = round((b["vs_nifty"] - o["vs_nifty"]) / (b["sd"] ** 2 / b["n"] + o["sd"] ** 2 / o["n"]) ** .5, 1)
    return out


def main(candles, filings, out):
    gb.load_all(candles, filings)
    for x in gb.G["ev"]:
        BAD.setdefault(x["s"], []).append((x["e"], x["jump"]))
    for v in BAD.values():
        v.sort()
    gb.G["blocked"] = blocked
    lb.init(candles, "live")
    js = [(b, c, p, s) for b in ("Jarvis", "Vision") for p in PERIODS for c in CHECKS for s in range(SEEDS + 1)]
    with ProcessPoolExecutor(4, mp_context=mp.get_context("fork")) as ex:
        rows = list(ex.map(job, js, chunksize=10))
    R = {(b, c, p, s): (t, d) for b, c, p, s, t, d in rows}
    doc, L = {}, []
    for b in ("Jarvis", "Vision"):
        for p in PERIODS:
            L += [f"## {b} {p}", "", "| Check | Middle % | Drop | Full run | Better / worse pairs | Middle gap |", "|---|---|---|---|---|---|"]
            for c in CHECKS:
                v = [R[b, c, p, s] for s in range(1, SEEDS + 1)]
                g = [x[0] - R[b, None, p, s][0] for s, x in enumerate(v, 1)]
                row = [round(float(np.median([x[0] for x in v])), 1), round(float(np.median([x[1] for x in v])), 1), R[b, c, p, 0][0],
                       sum(x > 0 for x in g), sum(x < 0 for x in g), round(float(np.median(g)), 1)]
                doc[f"{b} {p} {c}"] = row
                L.append(f"| {'none' if not c else f'fell {c[0]:.0%}, {c[1]} sessions'} | {row[0]} | {row[1]} | {row[2]} | {row[3]} / {row[4]} | {row[5]} |")
            L.append("")
    L += ["## Ultron: buys the check blocks against the rest (average per trade)", "", "| Period | Check | Blocked: n, avg %, vs NIFTY | Rest: n, avg %, vs NIFTY | t |", "|---|---|---|---|---|"]
    for p in PERIODS:
        for c in CHECKS[1:]:
            u = doc[f"Ultron {p} {c}"] = ultron(c, p)
            L.append(f"| {p} | {c[0]:.0%}, {c[1]} | " + " | ".join(f"{u[k]['n']}, {u[k]['avg']}, {u[k]['vs_nifty']}" for k in ("blocked", "rest")) + f" | {u.get('t')} |")
    json.dump(doc, open(out, "w"), indent=0, default=float)
    open(out.replace(".json", ".md"), "w").write("\n".join(L) + "\n")


if __name__ == "__main__":
    main(*sys.argv[1:])
