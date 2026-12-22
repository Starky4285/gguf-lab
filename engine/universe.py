"""The wider stock list for the bots: NIFTY 500 companies, on top of the watchlist.

The watchlist stays what the app shows and what the morning news covers. The bots also look for signals
in every NIFTY 500 stock that is "qualified" on the day: it traded UNIVERSE_MIN_TURNOVER or more a day
over the last 20 sessions and closed at UNIVERSE_MIN_PRICE or more. NIFTY 500 membership already leaves
out tiny and newly listed companies. The list is re-read from NSE Indices once a week and kept in
docs/data/universe.json; if the site cannot be reached the saved list is used.
"""
import csv
import datetime as dt
import io
import re

from . import news_finder as nf
from .config import DATA, UNIVERSE, UNIVERSE_MIN_PRICE, UNIVERSE_MIN_TURNOVER
from .util import load, now, parse, save, stamp

FILE = DATA / "universe.json"
SOURCES = [("NIFTY 500", "https://niftyindices.com/IndexConstituent/ind_nifty500list.csv"),
           ("NIFTY 500", "https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv"),
           ("NIFTY 500", "https://archives.nseindia.com/content/indices/ind_nifty500list.csv"),
           ("NIFTY 500", "https://www.niftyindices.com/IndexConstituent/ind_nifty500list.csv")]
TAG = "N500"                                    # the `lists` value of a stock that is not on the watchlist


def short_name(name: str) -> str:
    """'Reliance Industries Ltd.' -> 'Reliance Industries' (what headlines call the company)."""
    n = re.sub(r"\s*\(.*?\)", "", name or "")
    n = re.sub(r"[\s,]+(ltd|limited)\.?\s*$", "", n.strip(), flags=re.I)
    return n.strip(" .,") or name


def refresh(max_age_days=7, fetch=None) -> dict:
    """Re-read the list if the saved one is older than `max_age_days`. Returns the saved file's content."""
    old = load(FILE, {})
    if not UNIVERSE:
        return old
    if old.get("stocks") and old.get("updated") and now() - parse(old["updated"]) < dt.timedelta(days=max_age_days):
        return old
    for name, url in SOURCES:
        try:
            text = (fetch or nf.http_get)(url, tries=2).decode("utf-8-sig")
            rows = []
            for r in csv.DictReader(io.StringIO(text)):
                r = {(k or "").strip().lower(): (v or "").strip() for k, v in r.items()}
                sym = (r.get("symbol") or "").upper()
                if sym and r.get("series", "EQ") in ("EQ", "") and re.fullmatch(r"[A-Z0-9&_-]{1,20}", sym):
                    rows.append({"symbol": sym, "name": short_name(r.get("company name") or sym),
                                 "industry": r.get("industry") or ""})
            if len(rows) >= 300:
                new = {**old, "updated": stamp(), "source": name, "stocks": sorted(rows, key=lambda x: x["symbol"])}
                save(FILE, new)
                return new
        except Exception as e:                         # noqa: BLE001 - keep the saved list
            print(f"Universe: {url} not reachable: {e}", flush=True)
    return old


def nifty50(max_age_days=7, fetch=None) -> set:
    """NSE symbols of the NIFTY 50, re-read once a week and kept in the same file. Empty if never reached."""
    old = load(FILE, {})
    box = old.get("nifty50") or {}
    if box.get("symbols") and now() - parse(box["updated"]) < dt.timedelta(days=max_age_days):
        return set(box["symbols"])
    for _, url in SOURCES:
        try:
            text = (fetch or nf.http_get)(url.replace("nifty500list", "nifty50list"), tries=2).decode("utf-8-sig")
            syms = [r[2].strip() for r in csv.reader(io.StringIO(text)) if len(r) >= 5 and r[3].strip() == "EQ"]
            if 45 <= len(syms) <= 55:
                save(FILE, {**old, "nifty50": {"updated": stamp(), "symbols": sorted(syms)}})
                return set(syms)
        except Exception as e:                         # noqa: BLE001 - keep the saved list
            print(f"NIFTY 50: {url} not reachable: {e}", flush=True)
    return set(box.get("symbols") or [])


def extra_stocks(watchlist: list) -> list:
    """Universe stocks that are not on the watchlist, as news_finder Stock objects."""
    if not UNIVERSE:
        return []
    have = {s.symbol for s in watchlist} | {s.nse_symbol for s in watchlist}
    out = []
    for r in load(FILE, {}).get("stocks") or []:
        if r["symbol"] in have:
            continue
        search = f'"{r["name"]}"'
        out.append(nf.Stock(r["symbol"], "NSE", [TAG], "stock", search, r["symbol"] + ".NS",
                            r.get("industry") or "NIFTY 500", terms=nf.search_terms(search)))
    return out


def is_extra(stock) -> bool:
    return TAG in (stock.lists or [])


def qualified(bars: list) -> bool:
    """Liquid and not a penny stock, judged on the last 20 finished sessions."""
    b = bars[-20:]
    if len(b) < 20:
        return False
    return sum(x[4] * x[5] for x in b) / len(b) >= UNIVERSE_MIN_TURNOVER and b[-1][4] >= UNIVERSE_MIN_PRICE
