"""Past-data test of the monthly "Mark 7" idea against Vision and NIFTY 50 (30 Dec 2026). Test only: no bot reads this file.

    python mark7_bt.py nse.json.gz out.json

nse.json.gz = NSE's own daily price files, every stock that traded (built by engine/nextday_nse.py on claude/project-thread-z11oq7).
Rules were fixed by the request before the run. Readings of points it left open, also fixed before the run:
  * Sessions are counted on each stock's own candles, as the live Vision does.
  * The NIFTY 200-day check is made on the ranking day only, like Vision's.
  * The 2% skip applies to resizing a holding; a stock that enters or leaves is always traded.
  * Whole shares from Rs 1 lakh, as the live bots. A share dearer than its place is passed over for the next in rank (Vision does so too).
  * A holding that stops trading for good is paid out at its last close.
Vision = engine/vision.py + engine/paper.py: 98%/10 of the account per buy, holdings never resized, a buy without enough cash is refused.
"""
import gzip
import json
import math
import sys

import numpy as np

COST, CAP = 0.0012, 100_000.0


def ema(c, n):
    out = np.full(len(c), np.nan)
    if len(c) >= n:
        s, k = float(np.mean(c[:n])), 2 / (n + 1)
        out[n - 1] = s
        for i in range(n, len(c)):
            s = c[i] * k + s * (1 - k)
            out[i] = s
    return out


def load(path, only_today=False):
    doc = json.load(gzip.open(path, "rt", encoding="utf-8"))
    nif = [b for b in doc["nifty"] if b[0] >= "2011"]
    days = [b[0] for b in nif]
    ix = {d: i for i, d in enumerate(days)}
    keep = set(doc.get("today") or doc["bars"])
    names, T = sorted(doc["bars"]), len(days)
    K = len(names)
    M = {k: np.full((T, K), np.nan) for k in ("o", "c", "raw", "turn", "ema", "mom_v", "mom_7", "vol", "lock")}
    fixes, jumps = [], []
    for k, x in enumerate(names):
        rows, rw = doc["bars"][x], doc["raw"][x] if "raw" in doc else [b[4] for b in doc["bars"][x]]
        z = [(ix[b[0]], b, q) for b, q in zip(rows, rw) if b[0] in ix and b[2] > 0 and b[5] > 0]
        if len(z) < 30:
            continue
        t = np.array([a[0] for a in z])
        a = np.array([a[1][1:6] for a in z], float)
        raw = np.array([a[2] for a in z], float)
        # a rise of half or more overnight that stays = shares were consolidated; put older prices on the same scale.
        # Days with under Rs 20 lakh traded are missing from the files, so a rise across a gap of over 3 sessions is left alone.
        for i in range(1, len(a)):
            f = a[i, 0] / a[i - 1, 3]
            if t[i] - t[i - 1] <= 3 and f > 1.5 and a[i, 3] / a[i - 1, 3] > 1.5:
                a[:i, :4] *= f
                a[:i, 4] /= f
                fixes.append([x, days[t[i]], round(float(f), 2)])
        o, h, l, c, v = a.T
        r = np.append(np.nan, c[1:] / c[:-1] - 1)
        for i in np.flatnonzero(np.abs(r) > 0.35):
            jumps.append([x, days[t[i]], round(float(100 * r[i]))])
        n = len(c)
        s = np.cumsum(np.append(0, c * v))
        turn = np.full(n, np.nan)
        turn[19:] = (s[20:] - s[:-20]) / 20
        m7, mv, vol = (np.full(n, np.nan) for _ in range(3))
        if n > 252:
            i = np.arange(252, n)
            m7[i] = ((c[i - 21] / c[i - 126] - 1) + (c[i - 21] / c[i - 252] - 1)) / 2
            mv[i] = (c[i] / c[i - 126] + c[i] / c[i - 252]) / 2 - 1
            w = np.lib.stride_tricks.sliding_window_view(r[1:], 126)          # w[j] ends at session j + 126
            vol[126:] = w.std(axis=1, ddof=1) * math.sqrt(252)
        for key, y in (("o", o), ("c", c), ("raw", raw), ("turn", turn), ("ema", ema(c, 200)), ("mom_v", mv), ("mom_7", m7), ("vol", vol), ("lock", (h == l) & (r > 0.015))):
            M[key][t, k] = y
    W = {k: v for k, v in M.items()}
    lastbar = np.array([np.flatnonzero(~np.isnan(M["c"][:, k]))[-1] if (~np.isnan(M["c"][:, k])).any() else -1 for k in range(K)])
    f = M["c"].copy()
    for i in range(1, T):
        f[i] = np.where(np.isnan(f[i]), f[i - 1], f[i])
    nc = np.array([b[4] for b in nif], float)
    W.update(days=days, names=names, last=lastbar, ff=f, nc=nc, non=nc > ema(nc, 200), today=np.array([x in keep for x in names]))
    return W, {"stocks": K, "first": days[0], "last": days[-1], "rises_rescaled": fixes, "one_day_moves_over_35pct": len(jumps), "jumps": jumps}


def rank_days(days, start, off):
    by = {}
    for i, d in enumerate(days):
        if d >= start:
            by.setdefault(d[:7], []).append(i)
    return {v[min(off, len(v) - 1)] for v in by.values()}


def order(W, i, bot, univ):
    base = (W["raw"][i] >= 50) & (W["turn"][i] >= 25e7) & (W["c"][i] > W["ema"][i])
    if bot == "mark7":
        s = W["mom_7"][i] / W["vol"][i]
        base = base & (W["vol"][i] < 0.60) & (W["vol"][i] > 0)
    else:
        s = W["mom_v"][i]
    if univ == "today":
        base = base & W["today"]
    ks = np.flatnonzero(base & np.isfinite(s))
    return [int(k) for k in ks[np.argsort(-s[ks], kind="stable")]]


def weights(vol, cap=0.10, total=0.98):
    """Inverse volatility, no stock over `cap`; what the cap cuts off goes to the others."""
    w, free = np.zeros(len(vol)), np.ones(len(vol), bool)
    inv = 1 / np.array(vol)
    while free.any():
        left = total - cap * (~free).sum()
        w[free] = left * inv[free] / inv[free].sum()
        over = free & (w > cap + 1e-12)
        if not over.any():
            break
        w[over] = cap
        free &= ~over
    return w


def run(W, bot, cost=COST, cap=CAP, off=0, univ="all", start="2018-01-01", top=None, keep=None, locks=False, daily=False, strict=False, whole=True, part=False, half=0.5, log=None):
    top, keep = top or (15 if bot == "mark7" else 10), keep or (30 if bot == "mark7" else 20)
    days, C, O, FF = W["days"], W["c"], W["o"], W["ff"]
    T, s0 = len(days), next(i for i, d in enumerate(days) if d >= start)
    rd = rank_days(days, start, off)
    fl = (lambda x: math.floor(x + 1e-9)) if whole else float
    cash, pos, avg = cap, {}, {}
    sells, buys, curve = {}, [], [cap]                   # sells: k -> shares to sell (retried until it trades)
    n = {"buy": [], "sell": []}
    traded, refused, expo, pnl, gone, mult, moved = [], 0, [], {}, [], 1.0, []
    for i in range(s0, T):
        for k in list(sells):
            if np.isfinite(O[i, k]):
                q = min(sells.pop(k), pos[k])
                cash += q * O[i, k] * (1 - cost)
                pnl[k] = pnl.get(k, 0) + q * O[i, k] * (1 - cost)
                n["sell"].append(i)
                traded.append((i, q * O[i, k]))
                pos[k] -= q
                if pos[k] <= 1e-9:
                    del pos[k]
        for k, amt, q in buys:
            p = O[i, k]
            if not np.isfinite(p) or (locks and W["lock"][i, k] == 1):
                refused += 1
                continue
            q = fl(amt / p) if q is None else q
            if q * p * (1 + cost) > cash + 1e-6:
                if bot == "vision" and not part:
                    refused += 1
                    continue
                q = fl(cash / (1 + cost) / p)
            if q <= 0:
                refused += 1
                continue
            cash -= q * p * (1 + cost)
            pnl[k] = pnl.get(k, 0) - q * p * (1 + cost)
            pos[k] = pos.get(k, 0) + q
            n["buy"].append(i)
            traded.append((i, q * p))
        buys = []
        for k in list(pos):                              # stopped trading for good
            if W["last"][k] < i and W["last"][k] < T - 10:
                q = pos.pop(k)
                sells.pop(k, None)
                cash += q * FF[i, k] * (1 - cost)
                pnl[k] = pnl.get(k, 0) + q * FF[i, k] * (1 - cost)
                n["sell"].append(i)
                gone.append([W["names"][k], days[i]])
        eq = cash + sum(q * FF[i, k] for k, q in pos.items())
        curve.append(eq)
        for k, q in pos.items():
            if i and abs(FF[i, k] / FF[i - 1, k] - 1) > 0.3:
                moved.append([W["names"][k], days[i], round(float(100 * (FF[i, k] / FF[i - 1, k] - 1))), round(float(100 * q * FF[i - 1, k] / eq), 1)])
        expo.append(1 - cash / eq)
        on = bool(W["non"][i])
        if i in rd:
            od = order(W, i, bot, univ)
            stay = set(od[:keep])
            if bot == "vision":
                stay = stay if on else set()
                for k in pos:
                    if k not in stay:
                        sells[k] = pos[k]
                if on:
                    amt = 0.98 * eq / top / (1 + COST)
                    m = sum(k in stay for k in pos)
                    for k in od:
                        if m >= top:
                            break
                        if k in pos or (whole and C[i, k] > amt):
                            continue
                        buys.append((k, amt, None))
                        m += 1
                tg = None
            else:
                mult = 1.0 if on else half
                held = [k for k in od[:keep] if k in pos]
                bar = set()
                while True:
                    new = [k for k in od if k not in pos and k not in bar][:max(0, top - len(held))]
                    ks = held + new
                    w = mult * weights([W["vol"][i, k] for k in ks]) if ks else []
                    dear = {k for k, x in zip(ks, w) if k not in pos and C[i, k] > x * eq} if whole else set()
                    if not dear:
                        break
                    bar |= dear
                tg = dict(zip(ks, w))
                for k in pos:
                    if k not in tg:
                        sells[k] = pos[k]
                for k, x in tg.items():
                    d = fl(x * eq / C[i, k]) - pos.get(k, 0)
                    if d == 0 or abs(d) * C[i, k] < 0.02 * eq and (k in pos or strict):
                        continue
                    if d > 0:
                        buys.append((k, None, d))
                    else:
                        sells[k] = -d
            if log is not None:
                log.append({"day": days[i], "nifty_above_200": on, "eligible": len(od), "ranked": [W["names"][k] for k in od[:keep]],
                            "held": sorted(W["names"][k] for k in pos), "weights": {W["names"][k]: round(float(x), 4) for k, x in tg.items()} if tg else None})
        elif daily and bot == "mark7" and (1.0 if on else half) != mult:       # variant: halve / restore as soon as NIFTY crosses
            new = 1.0 if on else half
            for k, q in pos.items():
                if k in sells:
                    continue
                d = fl(q * new / mult) - q
                if d < 0:
                    sells[k] = -d
                elif d > 0:
                    buys.append((k, None, d))
            mult = new
    for k, q in pos.items():
        pnl[k] = pnl.get(k, 0) + q * FF[-1, k]
    return {"curve": np.array(curve), "s0": s0, "buy": n["buy"], "sell": n["sell"], "traded": traded, "refused": refused, "expo": np.array(expo), "gone": gone, "moved": moved,
            "best": sorted(((round(v), W["names"][k]) for k, v in pnl.items()), reverse=True)[:8], "worst": sorted((round(v), W["names"][k]) for k, v in pnl.items())[:5]}


PER = {"2018-22": ("2018", "2023"), "2023-26": ("2023", "2027"), "2018-26": ("2018", "2027")}


def stats(days, s0, curve, a, b):
    """curve[j] is the value at the close of session s0 - 1 + j."""
    ii = [i for i in range(s0, len(days)) if a <= days[i] < b]
    x = curve[ii[0] - s0:ii[-1] - s0 + 2]
    r = x[1:] / x[:-1] - 1
    return {"ret": round(float(100 * (x[-1] / x[0] - 1)), 1), "fall": round(100 * float((1 - x / np.maximum.accumulate(x)).max()), 1),
            "vol": round(100 * float(r.std() * 252 ** .5), 1), "ret_per_vol": round(float(r.mean() / r.std() * 252 ** .5), 2)}


def report(W, R):
    d, s0 = W["days"], R["s0"]
    out = {p: stats(d, s0, R["curve"], *ab) for p, ab in PER.items()}
    for p, (a, b) in PER.items():
        nn = lambda x: sum(a <= d[i] < b for i in x)       # noqa: E731
        e = [R["expo"][i - s0] for i in range(s0, len(d)) if a <= d[i] < b]
        if R.get("traded") is not None:
            tv = sum(v / R["curve"][i - s0] for i, v in R["traded"] if a <= d[i] < b)
            out[p] |= {"buys": nn(R["buy"]), "sells": nn(R["sell"]), "invested_avg": round(100 * float(np.mean(e))), "turnover_x_per_year": round(tv / 2 / (len(e) / 247), 1)}
    out["years"] = {y: stats(d, s0, R["curve"], y, str(int(y) + 1)) for y in map(str, range(2018, 2027))}
    return out


def short(W, R):
    return [[stats(W["days"], R["s0"], R["curve"], *PER[p])[k] for k in ("ret", "fall")] for p in PER]


def main(path, out):
    W, log = load(path)
    s0 = next(i for i, d in enumerate(W["days"]) if d >= "2018")
    res = {"data": log, "main": {}, "variants": {}}
    nif = {"curve": W["nc"][s0 - 1:], "s0": s0, "buy": [], "sell": [], "expo": np.ones(9999)}
    res["main"]["NIFTY 50"] = report(W, nif)
    A = {}
    for b in ("mark7", "vision"):
        lg = []
        R = A[b] = run(W, b, log=lg)
        res["main"][b] = report(W, R) | {"refused": R["refused"], "stopped_trading": R["gone"], "best": R["best"], "worst": R["worst"]}
        res["main"][b + ", double costs"] = report(W, run(W, b, cost=2 * COST))
        res[b + "_log"] = lg
        res["main"][b]["moves_over_30pct_while_held"] = R["moved"]
    ra, rb, rn = (x[1:] / x[:-1] - 1 for x in (A["mark7"]["curve"], A["vision"]["curve"], nif["curve"]))
    pair = list(zip(res["mark7_log"], res["vision_log"]))
    same = [len(set(x["held"]) & set(y["held"])) for x, y in pair if x["held"] and y["held"]]
    res["alike"] = {"corr_mark7_vision": round(float(np.corrcoef(ra, rb)[0, 1]), 2), "corr_mark7_nifty": round(float(np.corrcoef(ra, rn)[0, 1]), 2), "corr_vision_nifty": round(float(np.corrcoef(rb, rn)[0, 1]), 2),
                    "names_in_common_avg": round(float(np.mean(same)), 1), "mark7_names_avg": round(float(np.mean([len(x["held"]) for x, _ in pair])), 1), "vision_names_avg": round(float(np.mean([len(y["held"]) for _, y in pair])), 1),
                    "weak_market_months": sum(not x["nifty_above_200"] for x, _ in pair), "months": len(pair), "eligible_avg": round(float(np.mean([x["eligible"] for x, _ in pair])))}
    V = res["variants"]
    for b in ("mark7", "vision"):
        for nm, kw in {"today's lists only": dict(univ="today"), "Rs 1 crore account": dict(cap=1e7), "fractional shares": dict(whole=False), "no buying a stock locked at its upper limit": dict(locks=True),
                       "no charges": dict(cost=0)}.items():
            V[f"{b}: {nm}"] = short(W, run(W, b, **kw))
        V[f"{b}: fresh start in 2023"] = short_from(W, run(W, b, start="2023-01-01"))
    V["mark7: halve on the day NIFTY crosses"] = short(W, run(W, "mark7", daily=True))
    V["mark7: skip entries under 2% too"] = short(W, run(W, "mark7", strict=True))
    V["mark7: never halved"] = short(W, run(W, "mark7", half=1.0))
    V["mark7: all cash when NIFTY is weak"] = short(W, run(W, "mark7", half=1e-9, whole=False))
    V["vision: short of cash buys what it can"] = short(W, run(W, "vision", part=True))
    res["rank_day_luck"] = {b: [short(W, run(W, b, off=k)) for k in range(18)] for b in ("mark7", "vision")}
    json.dump(res, open(out, "w"), separators=(",", ":"))
    print(json.dumps({k: {p: v[p] for p in PER} | {"y": {y: z["ret"] for y, z in v["years"].items()}} for k, v in res["main"].items()}, indent=None).replace('}, "', '},\n "'))
    for k, v in V.items():
        print(k, v)
    for b, v in res["rank_day_luck"].items():
        print(b, "by rank day", [[x[p][0] for x in v] for p in range(3)])
    print(res["alike"])
    print({k: v for k, v in log.items() if k != "jumps"}, {b: (A[b]["gone"], A[b]["refused"], A[b]["best"], A[b]["worst"], A[b]["moved"]) for b in A})


def short_from(W, R):
    return [None, [stats(W["days"], R["s0"], R["curve"], "2023", "2027")[k] for k in ("ret", "fall")]]


if __name__ == "__main__":
    main(*sys.argv[1:])
