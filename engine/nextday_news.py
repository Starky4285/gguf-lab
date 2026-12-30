"""Company announcements to NSE made while the market was shut, for the past-data test in engine/nextday_bt.py.

    python -m engine.nextday_news 2024 news-2024.json.gz       (needs NSE: GitHub Actions)

Keeps time, heading and the start of the text for stocks of today's lists. Read-only.
"""
import gzip
import json
import sys
from concurrent.futures import ThreadPoolExecutor

from .calls import NSE, Nse
from .gap_data import symbols, when, windows


def main(y, out):
    syms, isin = symbols()
    nse, bad, seen = Nse(), [], []
    nse.get(NSE + "/companies-listing/corporate-filings-insider-trading")

    def one(w):
        try:
            d = json.loads(nse.get(f"{NSE}/api/corporate-announcements?index=equities&from_date={w[0]:%d-%m-%Y}&to_date={w[1]:%d-%m-%Y}").decode("utf-8", "replace"))
            return (d.get("data") if isinstance(d, dict) else d) or []
        except Exception as e:                         # noqa: BLE001
            bad.append(f"{w[0]} {str(e)[:80]}")
            return []
    rows = set()
    with ThreadPoolExecutor(4) as ex:
        for rs in ex.map(one, windows(int(y), 1)):
            seen.append(len(rs))
            for r in rs:
                s, t = isin.get(r.get("sm_isin") or "") or r.get("symbol"), when(r.get("an_dt"))
                if s in syms and t and not "09:15" <= t[11:] < "15:30":
                    rows.add((s, t, (r.get("desc") or "")[:60], " ".join((r.get("attchmntText") or "").split())[:180]))
    log = {"year": int(y), "days": len(seen), "failed": len(bad), "first": bad[:5], "most_a_day": max(seen), "all": sum(seen), "kept": len(rows)}
    print(log, flush=True)
    with gzip.open(out, "wt", encoding="utf-8") as f:
        json.dump({"log": log, "news": sorted(rows)}, f, separators=(",", ":"))


if __name__ == "__main__":
    main(*sys.argv[1:])
