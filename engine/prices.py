"""Daily candles and latest prices from Yahoo Finance's public chart data."""
import datetime as dt
import json
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

from . import news_finder as nf
from .config import IST


def chart(ticker: str, rng: str = "1y", interval: str = "1d") -> dict:
    """Returns {"bars": [[date, o, h, l, c, v], ...], "price": last price}."""
    last = None
    for attempt, host in enumerate(("query1", "query2", "query1")):
        url = (f"https://{host}.finance.yahoo.com/v8/finance/chart/"
               f"{urllib.parse.quote(ticker, safe='')}?range={rng}&interval={interval}&includePrePost=false")
        try:
            data = json.loads(nf.http_get(url, tries=2).decode("utf-8"))
            block = data.get("chart") or {}
            res = block.get("result")
            if not res:
                raise ValueError(f"no data ({block.get('error')})")
            res = res[0]
            q = (res.get("indicators") or {}).get("quote", [{}])[0]
            bars = []
            for i, t in enumerate(res.get("timestamp") or []):
                c = (q.get("close") or [None])[i] if i < len(q.get("close") or []) else None
                if c is None:
                    continue
                o = q["open"][i] or c
                h = q["high"][i] or max(o, c)
                l = q["low"][i] or min(o, c)
                v = q["volume"][i] or 0
                day = dt.datetime.fromtimestamp(t, IST).date().isoformat()
                row = [day, round(o, 2), round(h, 2), round(l, 2), round(c, 2), int(v)]
                if bars and bars[-1][0] == day:
                    bars[-1] = row                      # Yahoo sometimes repeats today's candle
                else:
                    bars.append(row)
            if not bars:
                raise ValueError("empty series")
            meta = res.get("meta") or {}
            return {"bars": bars, "price": meta.get("regularMarketPrice")}
        except Exception as e:                         # noqa: BLE001 - keep trying the other host
            last = e
            time.sleep(1 + attempt)
    raise RuntimeError(f"{ticker}: {last}")


def many(tickers, rng="1y", interval="1d", workers=4) -> tuple:
    out, errors = {}, {}

    def one(t):
        try:
            return t, chart(t, rng, interval), None
        except Exception as e:                         # noqa: BLE001
            return t, None, str(e)

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for t, res, err in ex.map(one, list(dict.fromkeys(tickers))):
            if res:
                out[t] = res
            else:
                errors[t] = err
    return out, errors
