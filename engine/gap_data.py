"""Past results filings from NSE, for the past-data test of the results-drift and quality ideas (engine/gap_bt.py).

    python -m engine.gap_data year 2024 part-2024.json.gz      one year of filings (needs NSE: GitHub Actions)
    python -m engine.gap_data merge parts/ gap-test/filings.json.gz
    python -m engine.gap_data accounts gap-test/filings.json.gz gap-test/accounts.json.gz

For every stock of today's lists it keeps: when a board met on results, when the results first came out (the exchange
announcement, usually hours before the detailed filing), and yearly profit, shareholders' funds and debt. Read-only.
"""
import csv
import datetime as dt
import gzip
import io
import json
import re
import sys
import time
import urllib.parse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import news_finder as nf
from .calls import NSE, Nse
from .config import WATCHLIST_CSV

RESULT = re.compile(r"financial\s+result|audited\s+result|quarterly\s+result", re.I)
OUTCOME = re.compile(r"outcome of board|financial result|result", re.I)


def symbols():
    """(symbols, {isin: symbol}) of the watchlist and today's NIFTY 500."""
    syms = {s.symbol for s in nf.load_watchlist(WATCHLIST_CSV, set(), include_inactive=False) if s.type == "stock"}
    isin = {}
    for url in ("https://niftyindices.com/IndexConstituent/ind_nifty500list.csv", "https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv"):
        try:
            for r in csv.DictReader(io.StringIO(nf.http_get(url, tries=2).decode("utf-8-sig"))):
                syms.add(r["Symbol"].strip())
                isin[r["ISIN Code"].strip()] = r["Symbol"].strip()
            return syms, isin
        except Exception as e:                         # noqa: BLE001
            print("list", url, e, flush=True)
    sys.exit("NIFTY 500 list not available")


def when(s):
    for f in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M", "%d-%b-%Y"):
        try:
            return dt.datetime.strptime((s or "").strip(), f).isoformat(timespec="minutes")
        except ValueError:
            pass
    return None


def day(s):
    w = when((s or "").title())
    return w[:10] if w else None


def windows(year, n):
    a, end = dt.date(year, 1, 1), min(dt.date(year, 12, 31), dt.date.today())
    while a <= end:
        b = min(a + dt.timedelta(days=n - 1), end)
        yield a, b
        a = b + dt.timedelta(days=1)


def year(y, out):
    y = int(y)
    syms, isin = symbols()
    nse, bad, count = Nse(), [], Counter()
    nse.get(NSE + "/companies-listing/corporate-filings-insider-trading")

    def rows(path, a, b):
        try:
            d = json.loads(nse.get(f"{NSE}/api/{path}&from_date={a:%d-%m-%Y}&to_date={b:%d-%m-%Y}").decode("utf-8", "replace"))
            d = d.get("data") if isinstance(d, dict) else d
            count[path.split("?")[0] + " max"] = max(count[path.split("?")[0] + " max"], len(d or []))
            return d or []
        except Exception as e:                         # noqa: BLE001
            bad.append(f"{path.split('?')[0]} {a} {str(e)[:80]}")
            return []

    def integrated(a, b):
        got = {}
        for p in range(1, 200):
            new = [r for r in rows(f"integrated-filing-results?index=equities&type=Integrated%20Filing-%20Financials&page={p}&size=500", a, b) if r["seq_Id"] not in got]
            got.update({r["seq_Id"]: r for r in new})
            if not new:
                break
        return list(got.values())
    meet, ann, fil = set(), set(), {}

    def name(r, k="symbol", i="sm_isin"):
        s = isin.get(r.get(i) or "") or r.get(k)
        return s if s in syms else None
    with ThreadPoolExecutor(4) as ex:
        m = ex.map(lambda w: rows("corporate-board-meetings?index=equities", *w), windows(y, 4))
        n = ex.map(lambda w: rows("corporate-announcements?index=equities", *w), windows(y, 1))
        q = ex.map(lambda w: rows("corporates-financial-results?index=equities&period=Quarterly", *w), windows(y, 3))
        g = ex.map(lambda w: integrated(*w), windows(y, 2) if y >= 2025 else [])
        for rs in m:
            for r in rs:
                s = name(r, "bm_symbol")
                if s and re.search(r"result", f"{r.get('bm_purpose')} {r.get('bm_desc')}", re.I) and day(r["bm_date"]):
                    meet.add((s, day(r["bm_date"])))
        for rs in n:
            for r in rs:
                s = name(r)
                t = when(r.get("an_dt"))
                if s and t and (OUTCOME.search(r.get("desc") or "") or RESULT.search(r.get("attchmntText") or "")):
                    ann.add((s, t, (r.get("desc") or "")[:40], int(bool(RESULT.search(f"{r.get('desc')} {r.get('attchmntText')}")))))
        for rs in q:
            for r in rs:
                s, t = name(r, i="isin"), when(r.get("broadCastDate") or r.get("filingDate"))
                if s and t and "xml" in (r.get("xbrl") or "").lower():
                    fil[r["xbrl"]] = [s, t, day(r["toDate"]), int(r["consolidated"] == "Consolidated"), None]
        for rs in g:
            for r in rs:
                s, t = name(r), when(r.get("broadcast_Date"))
                if s and t and "xml" in (r.get("xbrl") or "").lower():
                    fil[r["xbrl"]] = [s, t, day(r["qe_Date"]), int(r["consolidated"] == "Consolidated"), None]

    doc = {"meet": sorted(meet), "ann": sorted(ann), "fil": sorted(([*v[:4], u] for u, v in fil.items()), key=lambda v: v[:3]),
           "log": {"year": y, "bad": len(bad), "bad_first": [x for x, _ in Counter(bad).most_common(8)], "filings": len(fil), **count}}
    with gzip.open(out, "wt", encoding="utf-8") as f:
        json.dump(doc, f, separators=(",", ":"))
    print(doc["log"], len(meet), len(ann), flush=True)


def merge(folder, out):
    doc = {"meet": [], "ann": [], "fil": [], "log": []}
    for p in sorted(Path(folder).rglob("*.json.gz")):
        with gzip.open(p, "rt", encoding="utf-8") as f:
            d = json.load(f)
        for k in ("meet", "ann", "fil"):
            doc[k] += d[k]
        doc["log"].append({**d["log"], "meet": len(d["meet"]), "ann": len(d["ann"]), "read": len(d["fil"])})
    with gzip.open(out, "wt", encoding="utf-8") as f:
        json.dump(doc, f, separators=(",", ":"))
    Path(out).with_suffix("").with_suffix(".log.txt").write_text("\n".join(map(json.dumps, doc["log"])))


def accounts(filings, out):
    """Yearly profit, shareholders' funds and debt from Yahoo, which keeps only the last four years (March 2023 on).
    NSE's file server refuses its old detailed filings, but its list still tells when each year's accounts came out."""
    with gzip.open(filings, "rt", encoding="utf-8") as f:
        fil = json.load(f)["fil"]
    public = {}
    for s, t, q, _, _ in fil:
        if q and (s, q) not in public:
            public[s, q] = t
    tick = {s.symbol: s.yahoo for s in nf.load_watchlist(WATCHLIST_CSV, set(), include_inactive=False) if s.type == "stock"}
    tick.update({s: s + ".NS" for s in symbols()[0] if s not in tick})
    kinds = {"annualNetIncomeCommonStockholders": "np", "annualStockholdersEquity": "eqo", "annualTotalDebt": "debt"}

    def one(x):
        url = (f"https://query1.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/{urllib.parse.quote(x[1])}"
               f"?type={','.join(kinds)}&period1=1500000000&period2={int(time.time())}")
        try:
            return x[0], json.loads(nf.http_get(url, tries=3))["timeseries"]["result"]
        except Exception as e:                              # noqa: BLE001
            return x[0], str(e)[:60]
    rows, log = [], Counter()
    with ThreadPoolExecutor(3) as ex:
        for s, res in ex.map(one, sorted(tick.items())):
            if isinstance(res, str):
                log[res] += 1
                continue
            by = {}
            for r in res:
                k = r["meta"]["type"][0]
                for v in r.get(k) or []:
                    if v:
                        by.setdefault(v["asOfDate"], {})[kinds[k]] = float(v["reportedValue"]["raw"])
            for q, f in by.items():
                if "np" in f and "eqo" in f:
                    start = (dt.date.fromisoformat(q) - dt.timedelta(days=364)).isoformat()
                    late = (dt.date.fromisoformat(q) + dt.timedelta(days=120)).isoformat() + "T00:00"
                    log["publication time known" if (s, q) in public else "assumed 120 days later"] += 1
                    rows.append([s, public.get((s, q), late), q, 1, {"np": [[start, q, f["np"]]], "eqo": [[None, q, f["eqo"]]],
                                                                    **({"debt": [[None, q, f["debt"]]]} if "debt" in f else {})}])
                    log[q] += 1
    with gzip.open(out, "wt", encoding="utf-8") as f:
        json.dump({"fil": rows}, f, separators=(",", ":"))
    Path(out).with_suffix("").with_suffix(".log.txt").write_text(json.dumps(log, indent=0))


if __name__ == "__main__":
    {"year": year, "merge": merge, "accounts": accounts}[sys.argv[1]](*sys.argv[2:])
