"""Past results filings from NSE, for the past-data test of the results-drift and quality ideas (engine/gap_bt.py).

    python -m engine.gap_data year 2024 part-2024.json.gz      one year of filings (needs NSE: GitHub Actions)
    python -m engine.gap_data merge parts/ gap-test/filings.json.gz
    python -m engine.gap_data accounts gap-test/filings.json.gz gap-test/accounts.json.gz

For every stock of today's lists it keeps: when a board met on results, when the results first came out (the exchange
announcement, usually hours before the detailed filing), and the figures of the detailed filing (XBRL): profit, sales,
shareholders' funds, borrowings and operating cash flow, each with the moment it became public. Read-only.
"""
import csv
import datetime as dt
import gzip
import io
import json
import re
import sys
import time
import xml.etree.ElementTree as ET
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import news_finder as nf
from .calls import NSE, Nse
from .config import WATCHLIST_CSV

WANT = {
    "ProfitLossForPeriod": "np", "ProfitLossForThePeriod": "np", "ProfitLossFromOrdinaryActivitiesAfterTax": "np2",
    "ProfitOrLossAttributableToOwnersOfParent": "npo", "ProfitLossAfterTaxesMinorityInterestAndShareOfProfitLossOfAssociates": "npo",
    "RevenueFromOperations": "rev", "InterestEarned": "rev", "ProfitBeforeTax": "pbt", "ProfitLossFromOrdinaryActivitiesBeforeTax": "pbt",
    "ProfitBeforeExceptionalItemsAndTax": "pbx",
    "EquityAttributableToOwnersOfParent": "eqo", "Equity": "eq", "Capital": "cap", "ReservesAndSurplus": "res", "ReserveAndSurplus": "res",
    "Assets": "assets", "BorrowingsCurrent": "debtc", "BorrowingsNoncurrent": "debtn", "Borrowings": "debt",
    "CashFlowsFromUsedInOperatingActivities": "cfo", "DebtEquityRatio": "de"}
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


def facts(xml_bytes):
    """{short name: [[start, end, value], ...]} of the figures we want; only the company totals, no segments."""
    root, ctx, out = ET.fromstring(xml_bytes), {}, {}
    for c in root:
        if c.tag.endswith("}context"):
            if any(e.tag.rsplit("}", 1)[-1] in ("explicitMember", "typedMember") for e in c.iter()):
                continue
            d = {e.tag.rsplit("}", 1)[-1]: (e.text or "").strip() for e in c.iter()}
            ctx[c.get("id")] = (d.get("startDate"), d.get("endDate") or d.get("instant"))
    for el in root:
        k = WANT.get(el.tag.rsplit("}", 1)[-1])
        if k and el.get("contextRef") in ctx:
            try:
                row = [*ctx[el.get("contextRef")], float(el.text)]
            except (TypeError, ValueError):
                continue
            if row not in out.setdefault(k, []):
                out[k].append(row)
    return out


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


def accounts(filings, out, minutes=100, pause=1.0):
    """The yearly accounts (March filings) of every stock, one slow request at a time. NSE's file server refuses quick
    bulk downloads, so this never hurries, and it stops altogether when the server keeps saying no."""
    with gzip.open(filings, "rt", encoding="utf-8") as f:
        fil = json.load(f)["fil"]
    first = {}                                              # per stock and year: the first consolidated filing, else the first
    for s, t, q, con, u in fil:
        if q and q[5:7] == "03" and ((s, q) not in first or (con, first[s, q][1]) > (first[s, q][3], t)):
            first[s, q] = [s, t, q, con, u]
    todo = sorted(first.values(), key=lambda r: (r[2][:4] not in ("2022", "2017"), r[2], r[0]))
    got, log, refused, t0 = [], Counter(), 0, time.time()
    for s, t, q, con, u in todo:
        if time.time() - t0 > 60 * float(minutes) or refused >= 25:
            break
        try:
            got.append([s, t, q, con, facts(nf.http_get(u.replace("nsearchives.nseindia.in", "nsearchives.nseindia.com"), tries=1))])
            refused = 0
            log["read " + q[:4]] += 1
        except Exception as e:                              # noqa: BLE001
            log[f"{q[:4]} {str(e)[:40]}"] += 1
            refused += "403" in str(e)
        time.sleep(pause)
    with gzip.open(out, "wt", encoding="utf-8") as f:
        json.dump({"fil": got}, f, separators=(",", ":"))
    Path(out).with_suffix("").with_suffix(".log.txt").write_text(json.dumps({"wanted": len(todo), "read": len(got), "stopped_early": refused >= 25, **log}, indent=0))


if __name__ == "__main__":
    {"year": year, "merge": merge, "accounts": accounts}[sys.argv[1]](*sys.argv[2:])
