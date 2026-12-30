"""Past-data test of a bot that aims at tomorrow's top gainers (30 Dec 2026). Test only: no bot reads this file.

    python -m engine.nextday_nse ...  builds nse.json.gz: every NSE stock's own daily prices, and announcements (workflow nextday-nse.yml)
    python -m engine.nextday_bt nse.json.gz out.json evening|news|morning [workers]

Written down before the first run:
  Target      the 10 biggest close-to-close gainers of the next session among liquid stocks (20-day turnover Rs 25 crore+, price Rs 50+).
  Pickers     simple rules, and models (gradient boosted trees) refitted every January on earlier years only. All use
              only what is known at the close, plus published board-meeting (results) dates.
  Bot         buys the 5 best picks every day, equal money, compounding. Four ways to trade a pick: open to close, open to next open,
              close to close, close to open; and holding 5 sessions from the open with a fifth of the money a day.
  Charges     0.24% a round trip, 0.10% open to close (as Friday). Also run with double charges.
  Fills       no buying a stock that is locked at its upper circuit.
  Pass        chosen on 2018-22 only; then in BOTH 2018-22 and 2023-26: beats NIFTY 50 after charges, average trade above zero after
              DOUBLE charges, and beats equally jumpy random stocks with t >= 2 (months as the sample).
Morning     added before the first run, after Stark asked about news at 8:30 AM: the same bot choosing at about 9:08, when the
              pre-open price already shows what overnight and early-morning news did to each stock. Only the ways that buy at the open.
Second run  the first run used Yahoo candles and today's stock lists, which leaves out companies that failed. So everything was run
              again on NSE's own price files with every stock that traded. Same rules, same pass marks; holding 5 sessions from the
              close, and the 8:30 news pickers (announcements from the last close to 9:00 AM), were added before that run.
Reading it  NSE's official opening price is fixed in the 9:00-9:08 auction. A pick made at 9:08 comes too late to get it, so the 9:08
              rows that buy a gap-down at the open cannot be traded: at the 9:15 price the gain is below the charges.
"""
import gzip
import json
import re
import multiprocessing as mp
import sys
from concurrent.futures import ProcessPoolExecutor

import numpy as np
import pandas as pd

PERIODS = {"2018-22": ("2018-01-01", "2022-12-31"), "2023-26": ("2023-01-01", "9999")}
WAYS = {"open to close": 0.0010, "open to next open": 0.0024, "close to close": 0.0024, "close to open": 0.0024, "hold 5 from open": 0.0024, "hold 5 from close": 0.0024}
N, TOP = 5, 10
G = {}


NEWS = {"order": r"\border\b.*(?:receiv|bag|win|won|secur|award|worth|crore|valu)|(?:receiv|bag|win|won|secur|award).*\b(?:order|contract)|letter of (?:award|intent)|bagging|\bl1 bidder|lowest bidder",
        "approval": r"usfda|u\.s\. fda|\bfda\b|\banda\b|approval (?:from|for)|receives approval|patent", "deal": r"acqui|joint venture|\bmou\b|agreement|partnership|collaborat|amalgamation|merger|demerger|strategic",
        "results": r"financial result|results? for the|unaudited|audited result|outcome of board|integrated filing", "business": r"business update|sales (?:volume|update|figure)|provisional|production|monthly business|auto sales",
        "payout": r"dividend|bonus|buy ?back|split|sub-division", "money": r"preferential|qualified institution|\bqip\b|fund rais|raising of funds|warrants|rights issue", "press": r"press release|media release",
        "bad": r"penalt|show cause|resign|default|downgrad|search|\bgst\b.*(?:demand|order)|tax demand|litigation|fire\b|fraud", "expansion": r"capacity|commission|new plant|expansion|commence|launch", "rating": r"rating"}
DULL = r"loss of share|newspaper|trading window|esop|esos|book closure|record date|certificate under|shareholders meeting|analysts/institutional|investor meet|depositor"


def load(path):
    doc = json.load(gzip.open(path, "rt", encoding="utf-8"))
    days = [b[0] for b in doc["nifty"]]
    ix, names = {d: i for i, d in enumerate(days)}, sorted(doc["bars"])
    T, K = len(days), len(names)
    A, raw = np.full((5, T, K), np.nan), np.full((T, K), np.nan)
    for k, x in enumerate(names):
        for b, q in zip(doc["bars"][x], doc["raw"][x]):
            if b[0] in ix and b[2] > 0 and b[5] > 0:
                A[:, ix[b[0]], k] = b[1:6]
                raw[ix[b[0]], k] = q
    o, h, l, c, v = (pd.DataFrame(a) for a in A)
    nc = np.array([b[4] for b in doc["nifty"]], float)
    no = np.array([b[1] for b in doc["nifty"]], float)
    pc = c.shift(1)
    r = c / pc - 1
    yr = np.array([int(d[:4]) for d in days])
    turn = (c * v).rolling(20, min_periods=15).mean()
    ok = (turn.ge(pd.Series(np.where(yr < 2018, 5e7, 25e7)), axis=0) & pd.DataFrame(raw >= 50) & c.shift(60).notna()).values
    tr = np.maximum(h - l, np.maximum((h - pc).abs(), (l - pc).abs()))
    atr = tr.rolling(14, min_periods=10).mean() / c
    vx = v / v.shift(1).rolling(20, min_periods=15).mean()
    F = {f"r{n}": c / c.shift(n) - 1 for n in (1, 2, 3, 5, 10, 20, 60, 126, 252)}
    F |= {"gap": o / pc - 1, "body": c / o - 1, "range": (h - l) / c, "where": (c - l) / (h - l).where(h > l), "atr": atr, "volx": vx,
          "volx5": v.rolling(5).mean() / v.rolling(60, min_periods=40).mean(), "logturn": np.log(turn.where(turn > 0)), "price": pd.DataFrame(np.log(raw)),
          "quiet": tr.rolling(5).mean() / tr.rolling(60, min_periods=40).mean(), "high52": c / h.rolling(252, min_periods=60).max() - 1,
          "low52": c / l.rolling(252, min_periods=60).min() - 1, "high20": c / h.rolling(20).max() - 1, "vol20": r.rolling(20).std(), "vol60": r.rolling(60, min_periods=40).std(),
          "jumps60": (r > 0.05).rolling(60).sum(), "drops60": (r < -0.05).rolling(60).sum(), "max20": r.rolling(20).max(), "skew60": r.rolling(60, min_periods=40).skew(),
          "night20": (o / pc - 1).rolling(20).mean(), "day20": (c / o - 1).rolling(20).mean(), "e20": c / c.ewm(span=20).mean() - 1, "e50": c / c.ewm(span=50).mean() - 1}
    m = np.zeros((T + 1, K), bool)
    nm = {x: k for k, x in enumerate(names)}
    for x, d in doc["meet"]:
        i = int(np.searchsorted(days, d))
        if x in nm and i <= T and d <= "2027":
            m[i, nm[x]] = True
    m = m[:T]
    lead = lambda n: np.vstack([m[n:], np.zeros((n, K), bool)])           # noqa: E731
    F["res_today"], F["res_next"] = pd.DataFrame(m.astype(float)), pd.DataFrame(lead(1).astype(float))
    F["res_3"] = pd.DataFrame((lead(1) | lead(2) | lead(3)).astype(float))
    r1 = r.where(pd.DataFrame(ok))
    wide = lambda a: pd.DataFrame(np.repeat(np.asarray(a, float)[:, None], K, 1))      # noqa: E731
    ns = pd.Series(nc)
    F |= {"mkt1": wide(ns / ns.shift(1) - 1), "mkt20": wide(ns / ns.shift(20) - 1), "mktvol": wide((ns / ns.shift(1) - 1).rolling(20).std()), "breadth": wide((r1 > 0).sum(axis=1) / r1.notna().sum(axis=1))}
    for q in ("r1", "r5", "r20", "r126", "atr", "volx", "high52"):
        F["rank_" + q] = F[q].where(pd.DataFrame(ok)).rank(axis=1, pct=True)
    up = lambda x, n=1: x.shift(-n)                                      # noqa: E731
    ret = {"open to close": up(c) / up(o) - 1, "open to next open": up(o, 2) / up(o) - 1, "close to close": up(c) / c - 1,
           "close to open": up(o) / c - 1, "hold 5 from open": up(c, 5) / up(o) - 1, "hold 5 from close": up(c, 6) / up(c) - 1}
    og = (up(o) / c - 1).values.copy()
    lock_o = (up(h) == up(l)).values | np.any([np.abs(og - z) < 0.0015 for z in (0.05, 0.1, 0.2)], 0)
    lock_c = ((c >= h * 0.9995) & (r > 0.045)).values
    R = {}
    for w, x in ret.items():
        x = x.values.copy()
        x[lock_c if w.startswith("close") else lock_o] = np.nan
        x[np.abs(x) > 0.6] = np.nan
        R[w] = x
    nxt = (up(c) / c - 1).where(pd.DataFrame(ok)).values.copy()
    nxt[np.abs(nxt) > 0.6] = np.nan
    rk = pd.DataFrame(nxt).rank(axis=1, ascending=False).values
    lo = pd.DataFrame(nxt).rank(axis=1).values
    og[np.abs(og) > 0.6] = np.nan
    ogr = pd.DataFrame(np.where(ok, og, np.nan)).rank(axis=1, pct=True)
    mg = np.append(no[1:] / nc[:-1] - 1, np.nan)
    G["AM"] = {"am_gap": og.astype(np.float32), "am_rank": np.asarray(ogr, np.float32), "am_mkt": np.asarray(wide(mg), np.float32),
               "am_size": (og / atr.values).astype(np.float32), "am_res": (lead(1) | m).astype(np.float32)}
    # announcements after the close of session t (3:30 PM) and before 9:00 AM of session t + 1
    W = {k: np.zeros((T, K), np.float32) for k in list(NEWS) + ["any", "count"]}
    rx, dull = {k: re.compile(z, re.I) for k, z in NEWS.items()}, re.compile(DULL, re.I)
    for x, when, desc, text in doc["news"]:
        t = int(np.searchsorted(days, when[:10], "right")) - 1 if when[11:] >= "15:30" else int(np.searchsorted(days, when[:10], "left")) - 1
        if not 0 <= t < T or "09:00" <= when[11:] < "15:30" or x not in nm:
            continue
        s, k = desc + " | " + text, nm[x]
        W["count"][t, k] += 1
        if dull.search(s):
            continue
        W["any"][t, k] = 1
        for n, z in rx.items():
            if z.search(s):
                W[n][t, k] = 1
    G["NW"] = {"news_" + k: x for k, x in W.items()}
    print("news on eligible stock-days", {k: int((x[ok] > 0).sum()) for k, x in W.items()}, flush=True)
    G.update(px={"o": o.values, "h": h.values, "l": l.values, "c": c.values, "raw": raw, "turn": turn.values}, days=days, yr=yr, names=names, ok=ok & ~np.isnan(atr.values), F={k: np.asarray(x, np.float32) for k, x in F.items()}, R=R, nxt=nxt,
             top=rk <= TOP, bot=lo <= TOP, nc=nc, no=no, mon=np.array([d[:7] for d in days]))


def fit(a):
    """One target, one test year: trained on all earlier years, scores the test year."""
    import lightgbm as lgb
    what, y, seed = a if len(a) == 3 else (*a, 7)
    kind = what[:2] if what[:3] in ("am ", "nw ") else ""
    FF = {**G["F"], **(G["NW"] if kind else {}), **(G["AM"] if kind == "am" else {})}
    what, key = what[3:] if kind else what, what
    ok, yr = G["ok"], G["yr"]
    first = int(np.argmax(yr == y))
    tr = ok & ~np.isnan(G["nxt"]) & (yr >= 2012)[:, None]
    tr[first - 6:] = False                                               # no training outcome reaches into the test year
    te = ok & (yr == y)[:, None]
    if what in ("top", "bot"):
        lab, obj = G[what].astype(np.float32), "binary"
    else:
        x = np.where(ok, G["R"][what], np.nan)
        lab, obj = (x - np.nanmean(np.where(ok, x, np.nan), 1, keepdims=True)).clip(-0.1, 0.1).astype(np.float32), "regression"
        tr &= ~np.isnan(lab)
    X = lambda m: np.column_stack([f[m] for f in FF.values()])       # noqa: E731
    p = dict(objective=obj, learning_rate=0.05, num_leaves=31, min_data_in_leaf=500, feature_fraction=0.5, bagging_fraction=0.5, bagging_freq=1,
             lambda_l2=10, max_bin=63, num_threads=1, verbosity=-1, seed=seed)
    b = lgb.train(p, lgb.Dataset(X(tr), lab[tr]), 150)
    imp = dict(zip(FF, b.feature_importance("gain").round().tolist()))
    return key, y, te, b.predict(X(te)), imp


MODELS = ("top", "open to close", "hold 5 from open")
GROUPS = {"evening": ("top", "bot", "open to close", "close to close", "hold 5 from open"), "news": tuple("nw " + m for m in MODELS), "morning": tuple("am " + m for m in MODELS)}


def pickers(group):
    F, W, ok, M = G["F"], G["NW"], G["ok"], G["score"]
    g, z = G["AM"]["am_gap"], G["AM"]["am_size"]
    hot = F["rank_atr"] >= 0.8
    pick = lambda m, x: np.where(m, x, np.nan)                           # noqa: E731
    if group == "evening":
        S = {"Today's top gainers": F["r1"], "Today's gainers on 3x volume": pick(F["volx"] >= 3, F["r1"]), "Today's worst losers": -F["r1"],
             "5-day losers": -F["r5"], "Jumpiest stocks": F["atr"], "Most jumps of 5%+ in 60 days": F["jumps60"] + F["atr"],
             "6-month strongest": F["r126"], "New 52-week high, busiest": pick(F["high52"] > -0.01, F["volx"]),
             "Quiet coil near its high": pick(F["high52"] > -0.05, -F["quiet"]), "Volume rush, price flat": pick(np.abs(F["r1"]) < 0.01, F["volx"]),
             "Results tomorrow, strongest": pick(F["res_next"] > 0, F["r20"]), "Closed at the high, up 3-8%": pick((F["r1"] > .03) & (F["r1"] < .08) & (F["where"] > .9), F["volx"]),
             "Model: chance of top 10": M["top"], "Model: chance of top 10 minus bottom 10": M["top"] - M["bot"],
             "Model: best open to close": M["open to close"], "Model: best close to close": M["close to close"], "Model: best 5 sessions": M["hold 5 from open"],
             "Model: best close to close, jumpy only": pick(hot, M["close to close"])}
    elif group == "news":
        good = (W["news_order"] + W["news_approval"] + W["news_deal"] + W["news_expansion"] > 0) & (W["news_bad"] == 0)
        S = {f"8:30 news: {n}": pick(W["news_" + k] > 0, F["atr"]) for n, k in (("any real news", "any"), ("order win", "order"), ("approval", "approval"), ("deal", "deal"), ("results out overnight", "results"),
             ("business update", "business"), ("press release", "press"), ("bonus, split, buyback, dividend", "payout"), ("bad news", "bad"))}
        S |= {"8:30 news: good news, strongest stocks": pick(good, F["r126"]), "8:30 news: good news, up on volume yesterday": pick(good & (F["r1"] > 0), F["volx"]),
              "8:30 model: chance of top 10": M["nw top"], "8:30 model: best open to close": M["nw open to close"], "8:30 model: best 5 sessions": M["nw hold 5 from open"],
              "8:30 model, stocks with news: chance of top 10": pick(W["news_any"] > 0, M["nw top"]), "8:30 model, stocks with news: best open to close": pick(W["news_any"] > 0, M["nw open to close"])}
    else:
        good = (W["news_order"] + W["news_approval"] + W["news_deal"] + W["news_expansion"] > 0) & (W["news_bad"] == 0)
        S = {"9:08: biggest gap up": g, "9:08: gap up 1-4%, biggest": pick((g > .01) & (g < .04), g), "9:08: gap up 2%+ in a quiet stock": pick(g > .02, z),
             "9:08: gap up with real news": pick((W["news_any"] > 0) & (g > .01), g), "9:08: gap up with good news": pick(good & (g > .01), g), "9:08: gap up, results out": pick((W["news_results"] > 0) & (g > .01), g),
             "9:08: good news but no gap yet": pick(good & (np.abs(g) < .005), F["atr"]), "9:08: biggest gap down": -g, "9:08: gap down without news": pick(W["news_any"] == 0, -g),
             "9:08 model: chance of top 10": M["am top"], "9:08 model: best open to close": M["am open to close"], "9:08 model: best 5 sessions": M["am hold 5 from open"]}
    return {k: np.where(ok & np.isfinite(v), v, np.nan) for k, v in S.items()}


def span(p):
    a, b = PERIODS[p]
    t = [i for i, d in enumerate(G["days"]) if a <= d <= b]
    return t[0], t[-1]


def tstat(x, t):
    m = pd.Series(x).groupby(G["mon"][t]).mean()
    return round(float(m.mean() / (m.std() / len(m) ** .5)), 1) if len(m) > 3 else None


def picks(s, way):
    """The N best scores a day among stocks that could be bought."""
    s = np.where(np.isnan(G["R"][way]), np.nan, s) if way else s
    z = np.where(np.isnan(s), -np.inf, s)
    k = np.argsort(-z, axis=1, kind="stable")[:, :N]
    return k, np.isfinite(np.take_along_axis(z, k, 1))


def study(name, s):
    out = {}
    F, ok = G["F"], G["ok"]
    fifth = np.where(np.isnan(F["rank_atr"]), -1, np.minimum(F["rank_atr"] * 5, 4)).astype(int)
    for p in PERIODS:
        a, b = span(p)
        k, good = picks(s, None)
        hit = np.take_along_axis(G["top"], k, 1) & good
        bad = np.take_along_axis(G["bot"], k, 1) & good
        q = slice(a, b)
        o = {"hits_pct": round(100 * hit[q].sum() / max(good[q].sum(), 1), 1), "bottom10_pct": round(100 * bad[q].sum() / max(good[q].sum(), 1), 1),
             "chance_pct": round(100 * G["top"][q].sum() / ok[q].sum(), 1), "days_with_hit_pct": round(100 * hit[q].any(1).mean()), "ways": {}}
        for w, cost in WAYS.items():
            if name[0] in "89" and w.startswith("close"):
                continue
            R = np.where(ok, G["R"][w], np.nan)
            peer = np.full(R.shape, np.nan)
            for j in range(5):
                m = (fifth == j) & ~np.isnan(R)
                peer = np.where(fifth == j, (np.where(m, R, 0).sum(1) / np.maximum(m.sum(1), 1))[:, None], peer)
            k, good = picks(s, w)
            last = b + 1 - (6 if w == "hold 5 from close" else 5 if w[0] == "h" else 2 if "next" in w else 1)
            t = np.arange(a - 1, last)
            r = np.where(good, np.take_along_axis(R, k, 1), 0)[t]
            e = np.where(good, np.take_along_axis(R - peer, k, 1), 0)[t]
            n = good[t].sum(1)
            has = n > 0
            day = r.sum(1) / N                                          # unfilled places stay in cash
            sl = 5 if w[0] == "h" else 1
            f = lambda x: round(100 * (float(np.prod(1 + (day - x * n / N) / sl)) - 1), 1)       # noqa: E731
            cur = np.cumprod(1 + (day - cost * n / N) / sl)
            o["ways"][w] = dict(gross=round(100 * r.sum() / n.sum(), 3), net=round(100 * (r.sum() / n.sum() - cost), 3), net2=round(100 * (r.sum() / n.sum() - 2 * cost), 3),
                                vs_alike=round(100 * e.sum() / n.sum(), 3), t=tstat(e.sum(1)[has] / n[has], t[has]), total=f(cost), total_free=f(0), total2=f(2 * cost),
                                drop=round(100 * float((1 - cur / np.maximum.accumulate(cur)).max())), win=round(100 * float((np.where(good, np.take_along_axis(R, k, 1), np.nan)[t] > cost).sum() / n.sum())), trades=int(n.sum()))
        out[p] = o
    return name, out


def main(path, out, group, workers=4):
    load(path)
    last = G["yr"][-1]
    shape = G["ok"].shape
    G["score"], imp = {}, {}
    js = [(w, y) for y in range(last, 2017, -1) for w in GROUPS[group]]
    # the last evening of 2017 is scored by nobody, so the first pick is made on the first session of 2018
    with ProcessPoolExecutor(int(workers), mp_context=mp.get_context("fork")) as ex:
        for w, y, te, s, i in ex.map(fit, js):
            G["score"].setdefault(w, np.full(shape, np.nan))[te] = s
            imp[w] = i if y == last else imp.get(w)
    S = pickers(group)
    with ProcessPoolExecutor(int(workers), mp_context=mp.get_context("fork")) as ex:
        res = dict(ex.map(study, S.keys(), S.values()))
    yard = {}
    for p in PERIODS:
        a, b = span(p)
        rr = np.where(G["ok"], G["nxt"], np.nan)[a - 1:b]
        yard[p] = {"nifty": round(100 * (G["nc"][b] / G["nc"][a - 1] - 1), 1), "whole_list": round(100 * (float(np.prod(1 + np.nanmean(rr, 1))) - 1), 1), "days": b - a + 1, "stocks_a_day": int(G["ok"][a:b].sum(1).mean()),
                   "top10_avg_gain": round(100 * float(np.nanmean(G["nxt"][a:b][G["top"][a:b]])), 1), "top10_part_at_open": round(100 * float(np.nanmean(G["R"]["close to open"][a:b][G["top"][a:b]])), 1)}
    ok2 = {}
    for n, r in res.items():
        for w in r["2018-22"]["ways"]:
            q = [r[p]["ways"][w] | {"n": yard[p]["nifty"]} for p in PERIODS]
            v = [bool(x["total"] > x["n"] and x["net2"] > 0 and x["vs_alike"] > 0 and (x["t"] or 0) >= 2) for x in q]
            if v[0]:
                ok2[f"{n} | {w}"] = {"held_up": v[1], "total": [x["total"] for x in q], "net2": [x["net2"] for x in q], "t": [x["t"] for x in q]}
    print("passed 2018-22:", json.dumps(ok2, indent=0), flush=True)
    late = {}
    for n, x in S.items():                               # the last 62 evenings' picks, to replay on 5-minute prices
        k, g = picks(x, None)
        late[n] = {G["days"][t + 1]: [G["names"][i] for i, y in zip(k[t], g[t]) if y] for t in range(len(k) - 63, len(k) - 1)}
    json.dump(late, open(out.replace(".json", "-picks.json"), "w"), separators=(",", ":"))
    json.dump({"passed_2018_22": ok2, "last_day": G["days"][-1], "yard": yard, "pickers": res, "importance": {w: dict(sorted(i.items(), key=lambda z: -z[1])[:12]) for w, i in imp.items()}}, open(out, "w"), indent=0)


if __name__ == "__main__":
    main(*sys.argv[1:])
