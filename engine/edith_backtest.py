"""EDITH backtest: a fast intraday momentum bot on NIFTY 100 stocks, replayed on Yahoo's intraday candles.

The rules (as Stark described them, Dec 2026)
  Money     Rs 1,00,000 in two slots of Rs 50,000. No leverage.
  Stocks    NIFTY 100 only.
  Hours     Buys only from 9:30 to 2:30. Everything is sold at 3:15.
  Buy when all of these hold on a finished candle:
    1  the stock is up 1.5% to 5% on the day (against yesterday's close)
    2  the price is above VWAP
    3  volume so far today is at least 1.5x normal for that time of day (2x from 11:30 to 2:00)
    4  the candle closed green
    5  the close broke above the high of the previous 15 minutes
  Pick      rank by volume surge x % gain; never the same stock twice in a day
  Stop      0.6% below the buy price. From +0.8% it moves just above the buy price (enough to cover costs);
            from +1.2% it trails 0.4% below the highest price.
  Lock      when the day's profit or loss (booked + open) reaches Rs 1,000 either way, sell everything and
            stop until the next day.
  Costs     0.1% of each trade (fees + slippage), split across the buy and the sell.

How the replay fills orders (kept on the cautious side)
  - A buy signal on a finished candle is filled at the next candle's open.
  - A stop is checked against each candle's low before the candle's high moves the stop up, so a candle
    never both raises the trail and hits it.
  - If a candle opens below the stop, the sale is at that open, not at the stop.
  - "Normal volume for that time of day" = the average volume traded from 9:15 up to the same clock time
    over the previous 10 sessions (at least 5 needed).

Run:  python -m engine.edith_backtest --interval 1m   (about the last 29 days; Yahoo's limit for 1m)
      python -m engine.edith_backtest --interval 5m   (about the last 59 days)
Writes docs/data/edith_backtest/<interval>.json and .md
"""
import argparse
import concurrent.futures as cf
import csv
import datetime as dt
import gzip
import io
import json
import math
import statistics
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

IST = dt.timezone(dt.timedelta(hours=5, minutes=30), "IST")
OUT = Path(__file__).resolve().parent.parent / "docs" / "data" / "edith_backtest"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"

CFG = dict(
    capital=100_000.0, slots=2, slot_amount=50_000.0,
    buy_from=dt.time(9, 30), buy_until=dt.time(14, 30), exit_at=dt.time(15, 15),
    gain_min=0.015, gain_max=0.05,
    vol_mult=1.5, vol_mult_mid=2.0, mid_from=dt.time(11, 30), mid_until=dt.time(14, 0),
    lookback_min=15,
    stop=0.006, be_at=0.008, be_lock=0.001, trail_at=0.012, trail=0.004,
    day_lock=1_000.0,
    cost_round_trip=0.001,
    vol_days=10, vol_days_min=5,
)

# Fallback only: used if the official NIFTY 100 list cannot be downloaded. It may be slightly out of date.
FALLBACK_NIFTY100 = """ABB ADANIENSOL ADANIENT ADANIGREEN ADANIPORTS ADANIPOWER AMBUJACEM APOLLOHOSP ASIANPAINT DMART
AXISBANK BAJAJ-AUTO BAJFINANCE BAJAJFINSV BAJAJHLDNG BANKBARODA BEL BHARTIARTL BOSCHLTD BPCL BRITANNIA CANBK
CGPOWER CHOLAFIN CIPLA COALINDIA DABUR DIVISLAB DLF DRREDDY EICHERMOT ETERNAL GAIL GODREJCP GRASIM HAVELLS
HCLTECH HDFCBANK HDFCLIFE HEROMOTOCO HINDALCO HAL HINDUNILVR HINDZINC HYUNDAI ICICIBANK ICICIGI INDHOTEL IOC
INDIGO INFY IRFC ITC JINDALSTEL JIOFIN JSWENERGY JSWSTEEL KOTAKBANK LT LICI LODHA LTIM M&M MARUTI NAUKRI
NESTLEIND NTPC ONGC PIDILITIND PFC POWERGRID PNB RECLTD RELIANCE SBILIFE MOTHERSON SHREECEM SHRIRAMFIN
SIEMENS SBIN SOLARINDS SUNPHARMA SWIGGY TATACONSUM TMPV TATAPOWER TATASTEEL TCS TECHM TITAN TORNTPHARM TRENT
TVSMOTOR ULTRACEMCO UNITDSPR VBL VEDL WIPRO ZYDUSLIFE ENRIN BAJAJHFL CUMMINSIND""".split()

LIST_URLS = ["https://niftyindices.com/IndexConstituent/ind_nifty100list.csv",
             "https://archives.nseindia.com/content/indices/ind_nifty100list.csv",
             "https://nsearchives.nseindia.com/content/indices/ind_nifty100list.csv"]


def log(msg):
    print(f"{dt.datetime.now(IST):%H:%M:%S} {msg}", flush=True)


def http_get(url, timeout=25, tries=3):
    last = None
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*", "Accept-Encoding": "gzip"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = r.read()
                return gzip.decompress(data) if r.headers.get("Content-Encoding") == "gzip" else data
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (400, 401, 403, 404):
                break
            time.sleep(2 + attempt * 3)
        except Exception as e:                         # noqa: BLE001
            last = e
            time.sleep(1 + attempt * 2)
    raise RuntimeError(f"{type(last).__name__}: {last}")


def nifty100():
    for url in LIST_URLS:
        try:
            rows = list(csv.DictReader(io.StringIO(http_get(url, tries=2).decode("utf-8-sig"))))
            syms = [r["Symbol"].strip() for r in rows if r.get("Symbol")]
            if len(syms) >= 90:
                return syms, url
        except Exception as e:                         # noqa: BLE001
            log(f"NIFTY 100 list not reachable at {url}: {e}")
    return list(FALLBACK_NIFTY100), "built-in list (official list not reachable)"


# ------------------------------------------------------------------------------------------------
# Data
# ------------------------------------------------------------------------------------------------
def chart(ticker, interval, period1=None, period2=None, rng=None):
    q = {"interval": interval, "includePrePost": "false"}
    if rng:
        q["range"] = rng
    else:
        q["period1"], q["period2"] = str(int(period1)), str(int(period2))
    last = None
    for host in ("query1", "query2"):
        url = f"https://{host}.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(ticker, safe='')}?{urllib.parse.urlencode(q)}"
        try:
            res = json.loads(http_get(url).decode("utf-8"))["chart"]["result"][0]
            qq = res["indicators"]["quote"][0]
            out = []
            for i, t in enumerate(res.get("timestamp") or []):
                c = qq["close"][i]
                if c is None:
                    continue
                o, h, l = qq["open"][i] or c, qq["high"][i] or c, qq["low"][i] or c
                out.append((dt.datetime.fromtimestamp(t, IST), float(o), float(h), float(l), float(c), float(qq["volume"][i] or 0)))
            return out
        except Exception as e:                         # noqa: BLE001
            last = e
    raise RuntimeError(f"{ticker} {interval}: {last}")


def load_stock(sym, interval, days):
    tk = sym + ".NS"
    now = time.time()
    bars = []
    if interval == "1m":
        start = now - days * 86400
        while start < now:                             # Yahoo serves 1m in windows of up to 7 days
            end = min(start + 7 * 86400, now)
            try:
                bars += chart(tk, "1m", start, end)
            except Exception as e:                     # noqa: BLE001
                log(f"{sym}: {e}")
            start = end
    else:
        bars = chart(tk, interval, rng=f"{days}d")
    seen, uniq = set(), []
    for b in sorted(bars):
        if b[0] not in seen:
            seen.add(b[0])
            uniq.append(b)
    daily = chart(tk, "1d", rng="6mo")
    closes = {b[0].date(): b[4] for b in daily}
    return sym, uniq, closes


# ------------------------------------------------------------------------------------------------
# Per-day indicators
# ------------------------------------------------------------------------------------------------
def sessions(bars, step_min):
    """{date: [bar, ...]} for market hours only, dropping a session that is still running."""
    out = {}
    for b in bars:
        t = b[0].time()
        if dt.time(9, 15) <= t < dt.time(15, 30):
            out.setdefault(b[0].date(), []).append(b)
    today = dt.datetime.now(IST)
    if today.date() in out and today.time() < dt.time(15, 35):
        out.pop(today.date())
    return out


def prev_close(closes, day):
    ds = [d for d in closes if d < day]
    return closes[max(ds)] if ds else None


def build_day(day, sess, closes, step_min, cfg):
    """Indicators for one stock on one day: {time: dict}. sess = {date: bars} for that stock."""
    bars = sess.get(day)
    pc = prev_close(closes, day)
    if not bars or not pc:
        return None
    prior = sorted(d for d in sess if d < day)[-cfg["vol_days"]:]
    if len(prior) < cfg["vol_days_min"]:
        return None
    # normal cumulative volume at each clock time
    norm = {}
    for d in prior:
        cum = 0.0
        for b in sess[d]:
            cum += b[5]
            norm.setdefault(b[0].strftime("%H:%M"), []).append(cum)
    look = max(1, cfg["lookback_min"] // step_min)
    out, cum_v, cum_pv = {}, 0.0, 0.0
    for i, b in enumerate(bars):
        t, o, h, l, c, v = b
        cum_v += v
        cum_pv += v * (h + l + c) / 3
        key = t.strftime("%H:%M")
        n = norm.get(key)
        avg = statistics.fmean(n) if n and len(n) >= cfg["vol_days_min"] else None
        prevs = bars[max(0, i - look):i]
        out[t] = dict(i=i, o=o, h=h, l=l, c=c, v=v,
                      vwap=cum_pv / cum_v if cum_v else c,
                      gain=c / pc - 1,
                      surge=(cum_v / avg) if avg else None,
                      green=c > o,
                      prev_high=max(p[2] for p in prevs) if len(prevs) == look else None)
    return out


def is_buy(x, t_end, cfg):
    """All five buy rules on a finished candle. t_end = the time the candle finished."""
    if x["surge"] is None or x["prev_high"] is None:
        return False
    mid = cfg["mid_from"] <= t_end.time() < cfg["mid_until"]
    need = cfg["vol_mult_mid"] if mid else cfg["vol_mult"]
    return (cfg["gain_min"] <= x["gain"] <= cfg["gain_max"] and x["c"] > x["vwap"] and x["surge"] >= need
            and x["green"] and x["c"] > x["prev_high"])


# ------------------------------------------------------------------------------------------------
# Replay one day across all stocks
# ------------------------------------------------------------------------------------------------
def replay_day(day, ind, step_min, cfg):
    """ind = {sym: {time: indicators}}. Returns (trades, day summary)."""
    side = cfg["cost_round_trip"] / 2
    step = dt.timedelta(minutes=step_min)
    times = sorted({t for d in ind.values() for t in d})
    held, pending, traded, trades = {}, {}, set(), []
    realised, locked, lock_note = 0.0, False, None

    def sell(sym, price, t, why):
        nonlocal realised
        p = held.pop(sym)
        gross = (price - p["buy"]) * p["qty"]
        cost = side * (price + p["buy"]) * p["qty"]
        pnl = gross - cost
        realised += pnl
        trades.append(dict(day=day.isoformat(), symbol=sym, buy_time=p["t"].strftime("%H:%M"), buy=round(p["buy"], 2),
                           sell_time=t.strftime("%H:%M"), sell=round(price, 2), qty=p["qty"],
                           pnl=round(pnl, 2), pnl_pct=round(pnl / (p["buy"] * p["qty"]) * 100, 2), exit=why,
                           surge=round(p["surge"], 2), gain_at_buy=round(p["gain"] * 100, 2)))

    for t in times:
        # 1  fill yesterday-candle buy orders at this candle's open
        for sym in list(pending):
            x = ind[sym].get(t)
            if x is None:
                continue
            sig = pending.pop(sym)
            if locked or t.time() >= cfg["exit_at"]:
                continue
            qty = math.floor(cfg["slot_amount"] / (x["o"] * (1 + side)))
            if qty >= 1:
                held[sym] = dict(buy=x["o"], qty=qty, stop=x["o"] * (1 - cfg["stop"]), high=x["o"], t=t,
                                 surge=sig["surge"], gain=sig["gain"])
        # 2  3:15 close-out
        if t.time() >= cfg["exit_at"]:
            for sym in list(held):
                x = ind[sym].get(t)
                if x:
                    sell(sym, x["o"], t, "3:15 close")
            if not held:
                continue
        # 3  stops, then move stops with this candle's high
        for sym in list(held):
            x = ind[sym].get(t)
            if x is None:
                continue
            p = held[sym]
            if x["o"] <= p["stop"]:
                sell(sym, x["o"], t, _stop_name(p))
                continue
            if x["l"] <= p["stop"]:
                sell(sym, p["stop"], t, _stop_name(p))
                continue
            p["high"] = max(p["high"], x["h"])
            if p["high"] >= p["buy"] * (1 + cfg["be_at"]):
                p["stop"] = max(p["stop"], p["buy"] * (1 + cfg["be_lock"]))
                p["moved"] = max(p.get("moved", 0), 1)
            if p["high"] >= p["buy"] * (1 + cfg["trail_at"]):
                p["stop"] = max(p["stop"], p["high"] * (1 - cfg["trail"]))
                p["moved"] = 2
        # 4  daily lock on booked + open P&L at this candle's close
        if not locked:
            open_pnl = 0.0
            for sym, p in held.items():
                x = ind[sym].get(t)
                px = x["c"] if x else p["buy"]
                open_pnl += (px - p["buy"]) * p["qty"] - side * (px + p["buy"]) * p["qty"]
            total = realised + open_pnl
            if abs(total) >= cfg["day_lock"]:
                for sym in list(held):
                    x = ind[sym].get(t)
                    sell(sym, x["c"] if x else held[sym]["buy"], t, "Day lock " + ("profit" if total > 0 else "loss"))
                locked, lock_note = True, ("profit" if total > 0 else "loss")
                pending.clear()
        # 5  new buy signals on this finished candle
        t_end = t + step
        if locked or not (cfg["buy_from"] <= t_end.time() <= cfg["buy_until"]):
            continue
        free = cfg["slots"] - len(held) - len(pending)
        if free <= 0:
            continue
        cands = []
        for sym, d in ind.items():
            x = d.get(t)
            if x is None or sym in traded or sym in held or sym in pending:
                continue
            if is_buy(x, t_end, cfg):
                cands.append((x["surge"] * x["gain"] * 100, sym, x))
        for score, sym, x in sorted(cands, reverse=True)[:free]:
            pending[sym] = dict(surge=x["surge"], gain=x["gain"])
            traded.add(sym)
    for sym in list(held):                             # data ended early: sell at the last close seen
        last = max(ind[sym])
        sell(sym, ind[sym][last]["c"], last, "End of data")
    pnl = round(sum(x["pnl"] for x in trades), 2)
    return trades, dict(day=day.isoformat(), trades=len(trades), pnl=pnl, lock=lock_note)


def _stop_name(p):
    return {0: "Stop-loss", 1: "Breakeven stop", 2: "Trailing stop"}[p.get("moved", 0)]


# ------------------------------------------------------------------------------------------------
# Report
# ------------------------------------------------------------------------------------------------
def summarise(trades, days, cfg, nifty=None):
    pnls = [t["pnl"] for t in trades]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    eq, peak, mdd = cfg["capital"], cfg["capital"], 0.0
    for d in days:
        eq += d["pnl"]
        peak = max(peak, eq)
        mdd = max(mdd, (peak - eq) / peak)
    exits = {}
    for t in trades:
        e = exits.setdefault(t["exit"], {"count": 0, "pnl": 0.0})
        e["count"] += 1
        e["pnl"] = round(e["pnl"] + t["pnl"], 2)
    total = sum(pnls)
    return dict(
        days=len(days), days_traded=sum(1 for d in days if d["trades"]), trades=len(trades),
        win_rate=round(len(wins) / len(pnls) * 100, 1) if pnls else None,
        avg_win=round(statistics.fmean(wins), 2) if wins else None,
        avg_loss=round(statistics.fmean(losses), 2) if losses else None,
        profit_factor=round(sum(wins) / -sum(losses), 2) if losses and sum(losses) < 0 else None,
        total_pnl=round(total, 2), return_pct=round(total / cfg["capital"] * 100, 2),
        max_drawdown_pct=round(mdd * 100, 2),
        green_days=sum(1 for d in days if d["pnl"] > 0), red_days=sum(1 for d in days if d["pnl"] < 0),
        best_day=max((d["pnl"] for d in days), default=None), worst_day=min((d["pnl"] for d in days), default=None),
        lock_profit_days=sum(1 for d in days if d["lock"] == "profit"),
        lock_loss_days=sum(1 for d in days if d["lock"] == "loss"),
        exits=exits, nifty_pct=nifty,
    )


def inr(x):
    if x is None:
        return "-"
    neg, x = x < 0, abs(round(x))
    s = str(x)
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        s = ",".join(parts) + "," + tail
    return ("-" if neg else "") + "Rs " + s


def markdown(res):
    m = res["main"]
    lines = [f"# EDITH backtest ({res['interval']} candles)", "",
             f"Run {res['run_at']}. {res['first_day']} to {res['last_day']}: {m['days']} trading days, "
             f"{res['stocks_loaded']} of {res['stocks_listed']} NIFTY 100 stocks loaded ({res['list_source']}).", "",
             "| | Result |", "|---|---|",
             f"| Total P&L | {inr(m['total_pnl'])} ({m['return_pct']}%) |",
             f"| NIFTY 50 over the same days | {m['nifty_pct']}% |" if m["nifty_pct"] is not None else "| NIFTY 50 | - |",
             f"| Trades | {m['trades']} on {m['days_traded']} days |",
             f"| Win rate | {m['win_rate']}% |",
             f"| Average win / loss | {inr(m['avg_win'])} / {inr(m['avg_loss'])} |",
             f"| Profit factor | {m['profit_factor']} |",
             f"| Green / red days | {m['green_days']} / {m['red_days']} |",
             f"| Best / worst day | {inr(m['best_day'])} / {inr(m['worst_day'])} |",
             f"| Days stopped by +Rs 1,000 / -Rs 1,000 lock | {m['lock_profit_days']} / {m['lock_loss_days']} |",
             f"| Biggest drop from a high | {m['max_drawdown_pct']}% |", "",
             "## How trades ended", "", "| Exit | Trades | P&L |", "|---|---|---|"]
    for k, v in sorted(m["exits"].items(), key=lambda kv: -kv[1]["count"]):
        lines.append(f"| {k} | {v['count']} | {inr(v['pnl'])} |")
    lines += ["", "## If costs are higher", "", "| Cost per round trip | Total P&L | Win rate | Profit factor |", "|---|---|---|---|"]
    for c, s in res["cost_check"].items():
        lines.append(f"| {c} | {inr(s['total_pnl'])} ({s['return_pct']}%) | {s['win_rate']}% | {s['profit_factor']} |")
    lines += ["", "## Day by day", "", "| Day | Trades | P&L | Lock |", "|---|---|---|---|"]
    for d in res["days"]:
        lines.append(f"| {d['day']} | {d['trades']} | {inr(d['pnl'])} | {d['lock'] or ''} |")
    lines += ["", f"Data: {res['fetch']}", "", "Paper test on past prices only. Not investment advice."]
    return "\n".join(lines) + "\n"


def run(interval="1m", days=None, workers=6, data=None):
    step_min = int(interval.rstrip("m"))
    days = days or (29 if interval == "1m" else 59)
    t0 = time.time()
    if data is None:
        syms, src = nifty100()
        log(f"{len(syms)} stocks from {src}; loading {interval} candles for {days} days")
        data, failed = {}, []
        with cf.ThreadPoolExecutor(workers) as ex:
            futs = {ex.submit(load_stock, s, interval, days): s for s in syms}
            for f in cf.as_completed(futs):
                try:
                    sym, bars, closes = f.result()
                    if bars and closes:
                        data[sym] = (bars, closes)
                    else:
                        failed.append(futs[f])
                except Exception as e:                 # noqa: BLE001
                    failed.append(futs[f])
                    log(f"{futs[f]}: {e}")
        try:
            nb = chart("^NSEI", "1d", rng="3mo")
        except Exception:                              # noqa: BLE001
            nb = []
    else:
        syms, src, failed, nb = list(data), "test data", [], []
    fetch_note = f"{len(data)} stocks loaded in {time.time() - t0:.0f}s; not loaded: {', '.join(sorted(failed)) or 'none'}"
    log(fetch_note)
    sess = {s: sessions(b, step_min) for s, (b, c) in data.items()}
    all_days = sorted({d for s in sess.values() for d in s})
    results = {}
    for label, cost in (("main", CFG["cost_round_trip"]), ("0.24%", 0.0024), ("0.3%", 0.003)):
        cfg = dict(CFG, cost_round_trip=cost)
        trades, day_rows = [], []
        for day in all_days:
            ind = {}
            for s, ss in sess.items():
                x = build_day(day, ss, data[s][1], step_min, cfg)
                if x:
                    ind[s] = x
            if len(ind) < 0.5 * len(sess):             # warm-up days without enough volume history
                continue
            tr, row = replay_day(day, ind, step_min, cfg)
            trades += tr
            day_rows.append(row)
        results[label] = (trades, day_rows, cfg)
    trades, day_rows, cfg = results["main"]
    nifty = None
    if nb and day_rows:
        first, last = dt.date.fromisoformat(day_rows[0]["day"]), dt.date.fromisoformat(day_rows[-1]["day"])
        cl = {b[0].date(): b[4] for b in nb}
        start, end = prev_close(cl, first), cl.get(last)
        if start and end:
            nifty = round((end / start - 1) * 100, 2)
    res = dict(
        interval=interval, run_at=dt.datetime.now(IST).strftime("%d %b %Y %H:%M IST"),
        first_day=day_rows[0]["day"] if day_rows else None, last_day=day_rows[-1]["day"] if day_rows else None,
        stocks_listed=len(syms), stocks_loaded=len(data), list_source=src, fetch=fetch_note,
        settings={k: (v.strftime("%H:%M") if isinstance(v, dt.time) else v) for k, v in CFG.items()},
        main=summarise(trades, day_rows, cfg, nifty),
        cost_check={("0.1% (main)" if k == "main" else k): summarise(v[0], v[1], v[2]) for k, v in results.items()},
        days=day_rows, trades=trades,
    )
    return res


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--interval", choices=["1m", "5m"], default="1m")
    ap.add_argument("--days", type=int)
    a = ap.parse_args(argv)
    res = run(a.interval, a.days)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{a.interval}.json").write_text(json.dumps(res, indent=1))
    md = markdown(res)
    (OUT / f"{a.interval}.md").write_text(md)
    print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
