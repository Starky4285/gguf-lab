"""Downloads the past daily candles used by engine/lineup_bt.py into one compressed file.

    python -m engine.lineup_data out.json.gz [range]

Watchlist stocks, today's NIFTY 500, NIFTY 50. Read-only: it does not touch the bots or their accounts.
"""
import gzip
import json
import sys

from . import news_finder as nf
from .backtest import download, nifty500
from .config import WATCHLIST_CSV


def main(out, rng="10y"):
    wl = [s for s in nf.load_watchlist(WATCHLIST_CSV, set(), include_inactive=False) if s.type == "stock"]
    n500 = nifty500()
    tick = {s.yahoo: s.symbol for s in wl}
    tick.update({sym + ".NS": sym for sym, _, _ in n500 if sym not in tick.values()})
    data = download(["^NSEI"] + list(tick), rng)
    if "^NSEI" not in data:
        sys.exit("NIFTY candles not available")
    doc = {"nifty": data.pop("^NSEI"), "bars": {tick[t]: b for t, b in data.items()},
           "watchlist": sorted(s.symbol for s in wl), "sector": {sym: ind for sym, _, ind in n500},
           "missing": sorted(tick[t] for t in tick if t not in data)}
    with gzip.open(out, "wt", encoding="utf-8") as f:
        json.dump(doc, f, separators=(",", ":"))
    print(f"{len(doc['bars'])} of {len(tick)} stocks, {doc['nifty'][0][0]} to {doc['nifty'][-1][0]}; missing: {doc['missing']}")


if __name__ == "__main__":
    main(*sys.argv[1:])
