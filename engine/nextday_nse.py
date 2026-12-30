"""NSE's own daily price files for every stock that traded, including the ones that later failed or left the index,
plus company announcements made while the market was shut. For the past-data test in engine/nextday_bt.py.

    python -m engine.nextday_nse year 2024 part-2024.json.gz                 (needs NSE: GitHub Actions)
    python -m engine.nextday_nse build parts/ candles.json.gz nse.json.gz    (candles.json.gz gives NIFTY and the cross-check)

Read-only: it does not touch the bots or their accounts.
"""
import csv
import datetime as dt
import gzip
import io
import json
import re
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from . import news_finder as nf
from .calls import NSE, Nse
from .gap_data import when, windows

ARCH = "https://nsearchives.nseindia.com/content"
UDIFF = dt.date(2024, 7, 8)


def bhav(d):
    old = f"{ARCH}/historical/EQUITIES/{d:%Y}/{d:%b}/cm{d:%d%b%Y}bhav.csv.zip".replace(f"{d:%b}", f"{d:%b}".upper())
    new = f"{ARCH}/cm/BhavCopy_NSE_CM_0_0_0_{d:%Y%m%d}_F_0000.csv.zip".replace("/content/cm/", "/content/cm/")
    z = zipfile.ZipFile(io.BytesIO(nf.http_get(new if d >= UDIFF else old, tries=3, timeout=40)))
    out = []
    for r in csv.DictReader(io.StringIO(z.read(z.namelist()[0]).decode("utf-8", "replace"))):
        r = {(k or "").strip(): (v or "").strip() for k, v in r.items() if isinstance(v, str)}
        a = [r.get(k) for k in (("TckrSymb", "SctySrs", "ISIN", "OpnPric", "HghPric", "LwPric", "ClsPric", "TtlTradgVol") if d >= UDIFF else
                                ("SYMBOL", "SERIES", "ISIN", "OPEN", "HIGH", "LOW", "CLOSE", "TOTTRDQTY"))]
        if a[1] in ("EQ", "BE", "BZ") and not (a[2] or "").startswith("INF") and float(a[6]) * float(a[7]) > 2e6:
            out.append([a[0], a[2] or "", *map(float, a[3:7]), int(float(a[7]))])
    return out


def year(y, out):
    y = int(y)
    nse, bad = Nse(), []
    nse.get(NSE + "/companies-listing/corporate-filings-insider-trading")

    def price(d):
        try:
            return d.isoformat(), bhav(d)
        except Exception as e:                         # noqa: BLE001      holidays have no file
            if "404" not in str(e):
                bad.append(f"bhav {d} {str(e)[:80]}")
            return d.isoformat(), []

    def rows(a):
        path, (x, z) = a
        try:
            d = json.loads(nse.get(f"{NSE}/api/{path}?index=equities&from_date={x:%d-%m-%Y}&to_date={z:%d-%m-%Y}").decode("utf-8", "replace"))
            return (d.get("data") if isinstance(d, dict) else d) or []
        except Exception as e:                         # noqa: BLE001
            bad.append(f"{path} {x} {str(e)[:80]}")
            return []
    days = [a for a, _ in windows(y, 1)]
    with ThreadPoolExecutor(6) as ex:
        P = {d: r for d, r in ex.map(price, [d for d in days if d.weekday() < 5]) if r}
    news, meet = set(), set()
    with ThreadPoolExecutor(4) as ex:
        acts = [[r.get("symbol"), r.get("subject"), (when((r.get("exDate") or "").title()) or "")[:10]] for rs in ex.map(rows, [("corporates-corporateActions", w) for w in windows(y, 15)]) for r in rs]
        if y >= 2017:
            for rs in ex.map(rows, [("corporate-announcements", w) for w in windows(y, 1)]):
                for r in rs:
                    t = when(r.get("an_dt"))
                    if t and r.get("symbol") and not "09:15" <= t[11:] < "15:30":
                        news.add((r["symbol"], t, (r.get("desc") or "")[:60], " ".join((r.get("attchmntText") or "").split())[:180]))
            for rs in ex.map(rows, [("corporate-board-meetings", w) for w in windows(y, 4)]):
                for r in rs:
                    t = when((r.get("bm_date") or "").title())
                    if t and re.search(r"result", f"{r.get('bm_purpose')} {r.get('bm_desc')}", re.I):
                        meet.add((r.get("bm_symbol"), t[:10]))
    log = {"year": y, "days": len(P), "rows": sum(map(len, P.values())), "acts": len(acts), "news": len(news), "meet": len(meet), "failed": len(bad), "first": bad[:4]}
    print(log, flush=True)
    with gzip.open(out, "wt", encoding="utf-8", compresslevel=4) as f:
        json.dump({"log": log, "prices": P, "acts": acts, "news": sorted(news), "meet": sorted(meet)}, f, separators=(",", ":"))


def factor(subject):
    """What a split or bonus multiplies older prices by; 0 = a demerger or rights issue (take it from the open); None = nothing."""
    s, f = (subject or "").lower(), 1.0
    m = re.search(r"bonus.*?(\d+)\s*:\s*(\d+)", s)
    if m and "debenture" not in s and "preference" not in s:
        f *= int(m[2]) / (int(m[1]) + int(m[2]))
    m = re.search(r"(?:split|sub-?\s*division).*?r[es]\.?\s*([\d.]+).*?to.*?r[es]\.?\s*([\d.]+)", s)
    if m and 0 < float(m[2].strip(".")) < float(m[1].strip(".")):
        f *= float(m[2].strip(".")) / float(m[1].strip("."))
    if f != 1.0:
        return f
    return 0 if re.search(r"demerger|spin|scheme of arr|rights", s) else None


def build(folder, candles, out):
    parts = [json.load(gzip.open(p, "rt", encoding="utf-8")) for p in sorted(Path(folder).rglob("part-*.json.gz"))]
    Y = json.load(gzip.open(candles, "rt", encoding="utf-8"))
    up = {}

    def root(x):
        while up.setdefault(x, x) != x:
            up[x] = up[up[x]]
            x = up[x]
        return x
    P, last = {}, {}
    for d in parts:
        P.update(d["prices"])
    for d in sorted(P):                                 # a renamed company keeps its ISIN, a split one keeps its symbol
        for r in P[d]:
            if r[1]:
                up[root("i" + r[1])] = root("s" + r[0])
    B = {}
    for d in sorted(P):
        for r in P[d]:
            k = root("s" + r[0])
            b = B.setdefault(k, [])
            row = [d, *r[2:]]
            if b and b[-1][0] == d:
                if r[6] > b[-1][5]:
                    b[-1] = row
            else:
                b.append(row)
            last[k] = r[0]
    B = {k: b for k, b in B.items() if len(b) >= 60 and max(np.convolve([x[4] * x[5] for x in b], np.ones(20) / 20, "valid")) >= 5e7}
    acts = {}
    for d in parts:
        for s, sub, ex in d["acts"]:
            f = factor(sub)
            if f is not None and s and ex:
                acts.setdefault(root("s" + s), {}).setdefault(ex, []).append(f)
    bars, raw, used, big = {}, {}, 0, 0
    for k, b in B.items():
        F, a = np.ones(len(b)), sorted(acts.get(k, {}).items())
        ds = [x[0] for x in b]
        for ex, fs in a:
            i = int(np.searchsorted(ds, ex))
            if not 0 < i < len(b):
                continue
            seen = b[i][1] / b[i - 1][4]
            f = float(np.prod([x for x in set(fs) if x])) if any(fs) else (seen if seen < 0.97 else 1.0)
            if any(fs) and not 0.7 < seen / f < 1.4:     # the price did not move as the notice says: believe the price
                continue
            F[:i] *= f
            used += 1
        c = np.array([x[4] for x in b]) * F
        for i in range(1, len(b)):                      # a fall of a third or more overnight that no notice explains
            if b[i][1] * F[i] / c[i - 1] < 0.67 and c[i] / c[i - 1] < 0.67:
                F[:i] *= b[i][1] * F[i] / c[i - 1]
                c[:i] = np.array([x[4] for x in b[:i]]) * F[:i]
                big += 1
        n = last[k]
        bars[n] = [[x[0], *(round(p * q, 4) for p in x[1:5]), int(x[5] / q)] for x, q in zip(b, F)]
        raw[n] = [x[4] for x in b]
    name = lambda s: last.get(root("s" + s))            # noqa: E731
    news = [[name(s), *r] for d in parts for s, *r in d["news"] if name(s) in bars]
    meet = [[name(s), d1] for d in parts for s, d1 in d["meet"] if s and name(s) in bars]
    # cross-check with Yahoo
    dc, do = [], []
    for x, b in Y["bars"].items():
        if x in bars:
            A = {r[0]: r for r in bars[x]}
            prev = None
            for r in b:
                q = A.get(r[0])
                if q and r[0] >= "2018" and prev:
                    dc.append((r[4] / prev[0]) - (q[4] / prev[1]))
                    do.append((r[1] / r[4]) / (q[1] / q[4]) - 1)
                prev = (r[4], q[4]) if q else None
    dc, do = np.abs(dc), np.abs(do)
    today = set(Y["bars"])
    log = {"parts": [d["log"] for d in parts], "stocks": len(bars), "not_in_todays_lists": len(set(bars) - today), "todays_missing": sorted(today - set(bars))[:30],
           "days": len(P), "actions_used": used, "unexplained_falls": big, "news": len(news), "meet": len(meet),
           "yahoo_close_moves_agree_pct": round(100 * float((dc < 0.003).mean()), 2), "yahoo_open_same_pct": round(100 * float((do < 0.0005).mean()), 1),
           "yahoo_open_off_over_half_pct": round(100 * float((do > 0.005).mean()), 1)}
    print(json.dumps(log, indent=0), flush=True)
    nif = {r[0]: r for r in Y["nifty"]}
    days = [d for d in sorted(P) if d in nif]
    with gzip.open(out, "wt", encoding="utf-8", compresslevel=3) as f:
        json.dump({"nifty": [nif[d] for d in days], "bars": bars, "raw": raw, "watchlist": [], "sector": {}, "news": news, "meet": meet, "log": log, "today": sorted(today)}, f, separators=(",", ":"))


if __name__ == "__main__":
    {"year": year, "build": build}[sys.argv[1]](*sys.argv[2:])
