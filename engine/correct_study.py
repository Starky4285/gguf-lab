"""Would self-correction have helped? Runs the live decision code (engine/correct.py) over past candles.

    python -m engine.correct_study            5 years of Yahoo candles -> docs/data/backtest/correction.md and .json
    python -m engine.correct_study --local    only the candles saved in docs/data/bars (quick check)

A Rs 1 lakh account with 10 slots of Rs 10,000 trades the Jarvis rules day by day, buying only while NIFTY is above
its 50-day EMA. Four versions: fixed rules, brake only, fixes only, and both. Each decision only sees trades and
candles up to its own day. To see how much is luck, each version also runs on 40 random halves of the stock list.
Vision is tested with the brake only.
"""
import argparse
import random
import statistics
import sys

from . import backtest as bt
from . import correct as cx
from . import news_finder as nf
from .config import BARS, COST_PCT, WATCHLIST_CSV
from .util import load, save, stamp

VERSIONS = {"Fixed rules (as now)": (False, False), "Brake only": (True, False), "Fixes only": (False, True), "Brake and fixes": (True, True)}


def account(replay, days, all_days, brake, fix):
    """Trade day by day. Values count closed trades only."""
    st, by_in = cx.new_state(), {}
    open_, closed, pnl, curve, log = [], [], 0.0, [], []
    offset = all_days.index(days[0])
    for k, d in enumerate(days):
        opts = frozenset(f["opt"] for f in st["fixes"])
        if opts not in by_in:
            m = by_in[opts] = {}
            for t in replay.trades(opts):
                m.setdefault(t["in"], []).append(t)
        for t, size in [x for x in open_ if x[0]["out"] <= d]:
            open_.remove((t, size))
            pnl += size * t["ret"]
            closed.append(t)
        size = bt.CAPITAL / bt.SLOTS * (st["size"] if brake else 1)
        for t in sorted(by_in[opts].get(d, []), key=lambda t: t["rank"]):
            if len(open_) < bt.SLOTS and all(o["sym"] != t["sym"] for o, _ in open_):
                open_.append((t, size))
        curve.append((d, bt.CAPITAL + pnl))
        if brake or fix:
            for e in cx.step(st, all_days[:offset + k + 1], closed, bt.CAPITAL + pnl, replay, fixes=fix):
                log.append({"day": d, **e})
    return curve, closed, log


def vision_brake(curve, drop):
    """Vision's daily returns at half exposure while it is `drop` under its high (until half of that is made good)."""
    v, high, half, out = curve[0][1], curve[0][1], False, [curve[0]]
    paper_high = v
    for (_, a), (d, b) in zip(curve, curve[1:]):
        v *= 1 + (b / a - 1) * (0.5 if half else 1)
        paper_high = max(paper_high, b)
        fall = 1 - b / paper_high
        half = fall >= drop or (half and fall > drop / 2)
        out.append((d, v))
    return out


def run(name, S, nifty, start, liquid):
    all_days = nifty.d
    days = [d for d in all_days if d >= start]
    ok = {d: bool(nifty.e50[i] and nifty.c[i] > nifty.e50[i]) for i, d in enumerate(nifty.d)}
    warm = all_days[max(0, all_days.index(start) - 1)]
    res = {"stocks": len(S), "from": days[0], "to": days[-1], "menu": [], "versions": [], "vision": []}
    full = cx.Replay(S, lambda d: ok.get(d, False), warm, (lambda s: liquid))
    base = bt.trade_stats(full.trades(()))
    for opt in [None] + list(cx.MENU):
        t = full.trades([opt] if opt else [])
        yr = {}
        for x in t:
            yr.setdefault(x["in"][:4], []).append(x["ret"])
        res["menu"].append({"opt": opt, "text": cx.MENU[opt]["text"] if opt else "Rules as now", **bt.trade_stats(t),
                            "years": {y: round(100 * statistics.fmean(v), 2) for y, v in sorted(yr.items())}})
    rnd = random.Random(7)
    syms = sorted(S)
    halves = [cx.Replay({s: S[s] for s in rnd.sample(syms, len(syms) // 2)}, lambda d: ok.get(d, False), warm, (lambda s: liquid)) for _ in range(40)]
    fixed = None
    for label, (brake, fix) in VERSIONS.items():
        curve, closed, log = account(full, days, all_days, brake, fix)
        rows = [bt.curve_stats(account(h, days, all_days, brake, fix)[0]) for h in halves]
        tot = [r["total_pct"] for r in rows]
        fixed = fixed or tot
        res["versions"].append({"name": label, **bt.curve_stats(curve), **bt.trade_stats(closed),
                                "half_median": round(statistics.median(tot), 1),
                                "half_drop": round(statistics.median(r["max_drop_pct"] for r in rows), 1),
                                "half_better": sum(a > b for a, b in zip(tot, fixed)),
                                "events": {k: sum(e["type"] == k for e in log) for k in ("correct", "release", "keep", "undo")},
                                "fixes": [f"{e['day']} {e['opt']}" for e in log if e.get("opt") and e["type"] == "correct"]})
        bt.log(f"{name}: {label}: {res['versions'][-1]}")
    n200 = {d: bool(nifty.e200[i] and nifty.c[i] > nifty.e200[i]) for i, d in enumerate(nifty.d)}
    if len(days) > 260:
        curve, _ = bt.momentum_account(S, days, lambda d: n200.get(d, False))
        for label, c in (("Vision as now", curve), ("Half size while 10% under its high", vision_brake(curve, .10)),
                         ("Half size while 15% under its high", vision_brake(curve, .15))):
            res["vision"].append({"name": label, **bt.curve_stats(c)})
    return res


def report(results):
    L = ["# Would self-correction have helped?", "", f"Run {stamp()[:16].replace('T', ' ')} IST. The live correction code on past candles, "
         f"{100 * COST_PCT:.2f}% charges a side. Today's stock lists flatter every row; compare rows with each other.", ""]
    for name, r in results.items():
        L += [f"## {name} ({r['stocks']} stocks, {r['from']} to {r['to']})", "",
              "| Version | Return | Biggest drop | Trades | Win rate | Random halves: median return | median drop | better than fixed | Corrections / fixes kept / undone |",
              "|---|---|---|---|---|---|---|---|---|"]
        for v in r["versions"]:
            e = v["events"]
            L.append(f"| {v['name']} | {v['total_pct']:+.1f}% | {v['max_drop_pct']:.1f}% | {v['trades']} | {v.get('win_pct', '')}% | {v['half_median']:+.1f}% | "
                     f"{v['half_drop']:.1f}% | {v['half_better']} of 40 | {e['correct']} / {e['keep']} / {e['undo']} |")
        L += ["", "By year: " + "; ".join(f"{v['name']}: " + ", ".join(f"{y} {x:+.1f}%" for y, x in v["years"].items()) for v in r["versions"]), "",
              "Fixes made: " + "; ".join(f"{v['name']}: {', '.join(v['fixes']) or 'none'}" for v in r["versions"][2:]), "",
              "Each change on its own, every signal (average % a trade):", "", "| Change | Avg | Trades | Win rate | By year |", "|---|---|---|---|---|"]
        for m in r["menu"]:
            L.append(f"| {m['text']} | {m.get('avg_pct', 0):+.2f}% | {m['trades']} | {m.get('win_pct', '')}% | " + ", ".join(f"{y} {x:+.2f}" for y, x in m["years"].items()) + " |")
        L += [""] + [f"- {v['name']}: {v['total_pct']:+.1f}%, biggest drop {v['max_drop_pct']:.1f}%" for v in r["vision"]] + [""]
    return "\n".join(L) + "\nPaper test on past prices only. Not investment advice.\n"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--local", action="store_true")
    a = ap.parse_args(argv)
    wl = [s for s in nf.load_watchlist(WATCHLIST_CSV, set(), include_inactive=False) if s.type == "stock"]
    results = {}
    if a.local:
        from .run import file_key
        nifty = bt.Series("NIFTY", load(BARS / "index-NIFTY_50.json", {})["bars"])
        S = {s.symbol: bt.Series(s.symbol, b) for s in wl if len(b := load(BARS / f"{file_key(s.symbol)}.json", {}).get("bars") or []) >= 100}
        print(report({"Saved candles": run("Saved candles", S, nifty, nifty.d[260], False)}))
        return
    n500 = bt.nifty500()
    tick = {s.yahoo: s.symbol for s in wl}
    tick.update({sym + ".NS": sym for sym, _, _ in n500 if sym not in tick.values()})
    data = bt.download(["^NSEI"] + list(tick), "5y")
    if "^NSEI" not in data:
        sys.exit("NIFTY candles not available")
    nifty = bt.Series("NIFTY", data.pop("^NSEI"))
    S = {tick[t]: bt.Series(tick[t], b) for t, b in data.items()}
    start = nifty.d[260]
    wls, n5 = {s.symbol for s in wl}, {x[0] for x in n500}
    results["Watchlist"] = run("Watchlist", {k: v for k, v in S.items() if k in wls}, nifty, start, False)
    results["NIFTY 500, liquid stocks only"] = run("NIFTY 500", {k: v for k, v in S.items() if k in n5}, nifty, start, True)
    save(bt.OUT / "correction.json", {"generated": stamp(), "results": results})
    (bt.OUT / "correction.md").write_text(report(results), encoding="utf-8")


if __name__ == "__main__":
    main()
