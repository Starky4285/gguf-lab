"""EDITH v4: plan, feed test and backtest (Dec 2026).

EDITH v4 as Stark defined it: trades any stock on NSE (no hand-made list), at most Rs 1,00,000 in use,
stops for the day at +Rs 1,000 profit or -Rs 500 loss.

Plan (what this file tests)
  Stocks   The whole NSE equity list (series EQ only: no T2T/BE, no SME). Each day a stock is tradable only
           if, over the previous 20 sessions, it traded Rs 25 crore or more a day and closed at Rs 50 or more.
           Stocks up more than 8% (near a circuit) or with a frozen candle are left alone.
  Size     Each trade risks at most Rs 250 (shares x distance to the stop), and never more than what is
           left of the day's Rs 500 loss limit. Target = 2x the risk. At most 2 positions, no leverage.
  Day      Buys from 9:30 to 2:30, all sold at 3:15. At +Rs 1,000 or -Rs 500 (booked + open) it sells
           everything and stops until the next day. One trade per stock per day.
  Entries  Three are tested side by side:
           A  v3's rules: up 1.5-5%, above VWAP, volume 1.5x normal (2x 11:30-2:00), green candle, close above
              the previous 15 minutes' high. Stop: the previous 15 minutes' low.
           B  Opening-range breakout: close above the 9:15-9:30 high, above VWAP, volume 1.5x normal.
              Stop: the 9:15-9:30 low.
           C  VWAP pullback: a stock up 1.5-8% that dips to VWAP and closes back above it on a green candle,
              volume 1.5x normal. Stop: below the low of the dip.
           Stops narrower than 0.3% or wider than 2.5% of the price are skipped.
  Fills    Buy at the next candle's open; skip it if that open is already at or below the stop. A candle that
           touches both the stop and the target counts as a stop. A gap through the stop sells at the open.

Pass mark (step 2): profit in both the 1-minute and the 5-minute test at 0.24% costs, profit factor
1.2 or more, and not more than half the profit from the best 3 days.

Modes
  python -m engine.edith4 --mode feedtest     during market hours: can GitHub scan the whole market every minute?
  python -m engine.edith4 --mode backtest --interval 5m|1m
Reports go to docs/data/edith_backtest/v4_*.md and .json
"""
import argparse
import concurrent.futures as cf
import csv
import datetime as dt
import io
import json
import math
import statistics
import sys
import time
import urllib.request

from .edith_backtest import IST, OUT, chart, http_get, inr, log, prev_close, sessions

CFG = dict(
    capital=100_000.0, max_positions=2, risk_per_trade=250.0, reward_mult=2.0,
    day_profit=1_000.0, day_loss=500.0,
    buy_from=dt.time(9, 30), buy_until=dt.time(14, 30), exit_at=dt.time(15, 15),
    min_turnover=25e7, min_price=50.0, max_gain=0.08,
    stop_min=0.003, stop_max=0.025,
    vol_mult=1.5, vol_mult_mid=2.0, mid_from=dt.time(11, 30), mid_until=dt.time(14, 0),
    lookback_min=15, or_end=dt.time(9, 30),
    cost_round_trip=0.001, vol_days=10, vol_days_min=5,
)

LISTS = [
    ("NSE equity list", "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv"),
    ("NSE equity list", "https://archives.nseindia.com/content/equities/EQUITY_L.csv"),
    ("NIFTY Total Market (750)", "https://niftyindices.com/IndexConstituent/ind_niftytotalmarket_list.csv"),
    ("NIFTY 500", "https://niftyindices.com/IndexConstituent/ind_nifty500list.csv"),
]


# ------------------------------------------------------------------------------------------------
# Universe
# ------------------------------------------------------------------------------------------------
def universe():
    tried = []
    for name, url in LISTS:
        try:
            rows = list(csv.DictReader(io.StringIO(http_get(url, tries=2).decode("utf-8-sig"))))
            rows = [{k.strip().upper(): (v or "").strip() for k, v in r.items() if k} for r in rows]
            syms = [r["SYMBOL"] for r in rows if r.get("SYMBOL") and r.get("SERIES", "EQ") in ("EQ", "")]
            if len(syms) >= 400:
                return sorted(set(syms)), f"{name} ({len(syms)} stocks)", tried
            tried.append(f"{name}: only {len(syms)} rows")
        except Exception as e:                         # noqa: BLE001
            tried.append(f"{name}: {str(e)[:80]}")
            log(f"list not reachable: {name} {url}: {e}")
    raise RuntimeError("No stock list reachable: " + "; ".join(tried))


def daily(sym):
    bars = chart(sym + ".NS", "1d", rng="6mo")
    return sym, {b[0].date(): (b[4], b[4] * b[5]) for b in bars}


def load_daily(syms, workers=8):
    out, failed = {}, []
    with cf.ThreadPoolExecutor(workers) as ex:
        for f in cf.as_completed([ex.submit(daily, s) for s in syms]):
            try:
                s, d = f.result()
                if d:
                    out[s] = d
            except Exception as e:                     # noqa: BLE001
                failed.append(str(e).split(":")[0])
    return out, failed


def liquid_on(d, day, cfg):
    """Tradable on `day`: 20 sessions before it averaged min_turnover and the last close >= min_price."""
    prior = sorted(x for x in d if x < day)[-20:]
    if len(prior) < 15:
        return False
    avg = statistics.fmean(d[x][1] for x in prior)
    return avg >= cfg["min_turnover"] and d[prior[-1]][0] >= cfg["min_price"]


# ------------------------------------------------------------------------------------------------
# Indicators for one stock on one day
# ------------------------------------------------------------------------------------------------
def build_day(day, sess, pc, step_min, cfg):
    bars = sess.get(day)
    if not bars or not pc:
        return None
    prior = sorted(d for d in sess if d < day)[-cfg["vol_days"]:]
    if len(prior) < cfg["vol_days_min"]:
        return None
    norm = {}
    for d in prior:
        cum = 0.0
        for b in sess[d]:
            cum += b[5]
            norm.setdefault(b[0].strftime("%H:%M"), []).append(cum)
    look = max(1, cfg["lookback_min"] // step_min)
    out, cum_v, cum_pv = {}, 0.0, 0.0
    or_h = or_l = None
    for i, b in enumerate(bars):
        t, o, h, l, c, v = b
        cum_v += v
        cum_pv += v * (h + l + c) / 3
        if t.time() < cfg["or_end"]:
            or_h = h if or_h is None else max(or_h, h)
            or_l = l if or_l is None else min(or_l, l)
        n = norm.get(t.strftime("%H:%M"))
        avg = statistics.fmean(n) if n and len(n) >= cfg["vol_days_min"] else None
        prevs = bars[max(0, i - look):i]
        recent = bars[max(0, i - 2):i + 1]
        out[t] = dict(o=o, h=h, l=l, c=c, v=v, vwap=cum_pv / cum_v if cum_v else c, gain=c / pc - 1,
                      surge=(cum_v / avg) if avg else None, green=c > o, frozen=h <= l,
                      prev_high=max(p[2] for p in prevs) if len(prevs) == look else None,
                      prev_low=min(p[3] for p in prevs) if len(prevs) == look else None,
                      dip_low=min(p[3] for p in recent),
                      or_h=or_h if t.time() >= cfg["or_end"] else None, or_l=or_l)
    return out


def vol_ok(x, t_end, cfg):
    if x["surge"] is None:
        return False
    mid = cfg["mid_from"] <= t_end.time() < cfg["mid_until"]
    return x["surge"] >= (cfg["vol_mult_mid"] if mid else cfg["vol_mult"])


def signal(kind, x, t_end, cfg):
    """Stop price if the candle gives a buy, else None."""
    if x["frozen"] or x["gain"] > cfg["max_gain"]:
        return None
    if kind == "A":
        if (x["prev_high"] and 0.015 <= x["gain"] <= 0.05 and x["c"] > x["vwap"] and vol_ok(x, t_end, cfg)
                and x["green"] and x["c"] > x["prev_high"]):
            return x["prev_low"]
    elif kind == "B":
        if (x["or_h"] and x["gain"] > 0 and x["c"] > x["or_h"] and x["c"] > x["vwap"]
                and x["surge"] is not None and x["surge"] >= cfg["vol_mult"]):
            return x["or_l"]
    elif kind == "C":
        if (0.015 <= x["gain"] <= cfg["max_gain"] and x["l"] <= x["vwap"] * 1.002 and x["c"] > x["vwap"]
                and x["green"] and x["surge"] is not None and x["surge"] >= cfg["vol_mult"]):
            return min(x["dip_low"], x["vwap"]) * 0.999
    return None


# ------------------------------------------------------------------------------------------------
# One day, all stocks
# ------------------------------------------------------------------------------------------------
def replay_day(day, ind, step_min, cfg, kind):
    side = cfg["cost_round_trip"] / 2
    step = dt.timedelta(minutes=step_min)
    times = sorted({t for d in ind.values() for t in d})
    held, pending, traded, trades = {}, {}, set(), []
    realised, locked, lock_note = 0.0, False, None

    def sell(sym, price, t, why):
        nonlocal realised
        p = held.pop(sym)
        pnl = (price - p["buy"]) * p["qty"] - side * (price + p["buy"]) * p["qty"]
        realised += pnl
        trades.append(dict(day=day.isoformat(), symbol=sym, buy_time=p["t"].strftime("%H:%M"), buy=round(p["buy"], 2),
                           stop=round(p["stop"], 2), target=round(p["target"], 2), sell_time=t.strftime("%H:%M"),
                           sell=round(price, 2), qty=p["qty"], value=round(p["buy"] * p["qty"]), pnl=round(pnl, 2),
                           risk=round(p["risk"], 2), exit=why))

    def open_risk():
        return sum((p["buy"] - p["stop"]) * p["qty"] for p in held.values())

    for t in times:
        # fills at this candle's open
        for sym in list(pending):
            x = ind[sym].get(t)
            if x is None:
                continue
            stop = pending.pop(sym)
            if locked or t.time() >= cfg["exit_at"] or len(held) >= cfg["max_positions"]:
                continue
            px = x["o"]
            dist = px - stop
            if dist <= 0 or dist / px < cfg["stop_min"] or dist / px > cfg["stop_max"]:
                continue
            budget = min(cfg["risk_per_trade"], cfg["day_loss"] + min(realised, 0) - open_risk())
            invested = sum(p["buy"] * p["qty"] for p in held.values())
            qty = min(math.floor(budget / dist), math.floor((cfg["capital"] - invested) / (px * (1 + side))))
            if qty < 1 or qty * dist < 50:
                continue
            held[sym] = dict(buy=px, qty=qty, stop=stop, target=px + cfg["reward_mult"] * dist, t=t, risk=qty * dist)
        if t.time() >= cfg["exit_at"]:
            for sym in list(held):
                x = ind[sym].get(t)
                if x:
                    sell(sym, x["o"], t, "3:15 close")
            continue
        for sym in list(held):
            x = ind[sym].get(t)
            if x is None:
                continue
            p = held[sym]
            if x["o"] <= p["stop"]:
                sell(sym, x["o"], t, "Stop-loss")
            elif x["l"] <= p["stop"]:
                sell(sym, p["stop"], t, "Stop-loss")
            elif x["o"] >= p["target"]:
                sell(sym, x["o"], t, "Target 2:1")
            elif x["h"] >= p["target"]:
                sell(sym, p["target"], t, "Target 2:1")
        if not locked:
            open_pnl = 0.0
            for sym, p in held.items():
                x = ind[sym].get(t)
                px = x["c"] if x else p["buy"]
                open_pnl += (px - p["buy"]) * p["qty"] - side * (px + p["buy"]) * p["qty"]
            total = realised + open_pnl
            if total >= cfg["day_profit"] or total <= -cfg["day_loss"]:
                for sym in list(held):
                    x = ind[sym].get(t)
                    sell(sym, x["c"] if x else held[sym]["buy"], t, "Day cap " + ("+1,000" if total > 0 else "-500"))
                locked, lock_note = True, ("profit" if total > 0 else "loss")
                pending.clear()
        t_end = t + step
        if locked or not (cfg["buy_from"] <= t_end.time() <= cfg["buy_until"]):
            continue
        free = cfg["max_positions"] - len(held) - len(pending)
        if free <= 0:
            continue
        cands = []
        for sym, d in ind.items():
            x = d.get(t)
            if x is None or sym in traded or sym in held or sym in pending:
                continue
            stop = signal(kind, x, t_end, cfg)
            if stop:
                cands.append(((x["surge"] or 0) * x["gain"], sym, stop))
        for _, sym, stop in sorted(cands, reverse=True)[:free]:
            pending[sym] = stop
            traded.add(sym)
    for sym in list(held):
        last = max(ind[sym])
        sell(sym, ind[sym][last]["c"], last, "End of data")
    return trades, dict(day=day.isoformat(), trades=len(trades), pnl=round(sum(x["pnl"] for x in trades), 2), cap=lock_note)


def summarise(trades, days, cfg):
    pnls = [t["pnl"] for t in trades]
    wins, losses = [p for p in pnls if p > 0], [p for p in pnls if p <= 0]
    eq, peak, mdd = cfg["capital"], cfg["capital"], 0.0
    for d in days:
        eq += d["pnl"]
        peak = max(peak, eq)
        mdd = max(mdd, (peak - eq) / peak)
    total = sum(pnls)
    top3 = sum(sorted((d["pnl"] for d in days), reverse=True)[:3])
    exits = {}
    for t in trades:
        e = exits.setdefault(t["exit"], [0, 0.0])
        e[0] += 1
        e[1] = round(e[1] + t["pnl"], 2)
    return dict(days=len(days), trades=len(trades), total=round(total, 2), ret=round(total / cfg["capital"] * 100, 2),
                win_rate=round(len(wins) / len(pnls) * 100, 1) if pnls else None,
                avg_win=round(statistics.fmean(wins), 2) if wins else None,
                avg_loss=round(statistics.fmean(losses), 2) if losses else None,
                pf=round(sum(wins) / -sum(losses), 2) if losses and sum(losses) < 0 else None,
                green=sum(d["pnl"] > 0 for d in days), red=sum(d["pnl"] < 0 for d in days),
                cap_profit=sum(d["cap"] == "profit" for d in days), cap_loss=sum(d["cap"] == "loss" for d in days),
                top3_share=round(top3 / total * 100) if total > 0 else None,
                mdd=round(mdd * 100, 2), avg_value=round(statistics.fmean(t["value"] for t in trades)) if trades else None,
                exits=exits)


def backtest(interval, days=None, workers=8):
    step_min = int(interval.rstrip("m"))
    days = days or (29 if interval == "1m" else 59)
    t0 = time.time()
    syms, src, tried = universe()
    log(f"{src}; loading daily candles")
    dly, dfail = load_daily(syms, workers)
    last = max(max(d) for d in dly.values())
    liquid = [s for s, d in dly.items() if any(liquid_on(d, x, CFG) for x in sorted(d)[-days * 5 // 7:] + [last + dt.timedelta(days=1)])]
    log(f"{len(dly)} with daily data, {len(liquid)} liquid at some point; loading {interval} candles")

    def intraday(sym):
        now = time.time()
        bars = []
        if interval == "1m":
            start = now - days * 86400
            while start < now:
                end = min(start + 7 * 86400, now)
                bars += chart(sym + ".NS", "1m", start, end)
                start = end
        else:
            bars = chart(sym + ".NS", interval, rng=f"{days}d")
        return sym, sorted(set(bars))

    data, ifail = {}, []
    with cf.ThreadPoolExecutor(workers) as ex:
        futs = {ex.submit(intraday, s): s for s in liquid}
        for f in cf.as_completed(futs):
            try:
                s, b = f.result()
                if b:
                    data[s] = b
            except Exception:                          # noqa: BLE001
                ifail.append(futs[f])
    fetch = (f"{src}. Daily data for {len(dly)} stocks ({len(dfail)} failed); {interval} candles for {len(data)} of "
             f"{len(liquid)} liquid stocks ({len(ifail)} failed); {time.time() - t0:.0f}s.")
    log(fetch)
    sess = {s: sessions(b, step_min) for s, b in data.items()}
    all_days = sorted({d for s in sess.values() for d in s})
    ind_by_day = {}
    for day in all_days:
        ind = {}
        for s, ss in sess.items():
            if day not in ss or not liquid_on(dly[s], day, CFG):
                continue
            x = build_day(day, ss, prev_close({k: v[0] for k, v in dly[s].items()}, day), step_min, CFG)
            if x:
                ind[s] = x
        if len(ind) >= 50:
            ind_by_day[day] = ind
    res = dict(interval=interval, run_at=dt.datetime.now(IST).strftime("%d %b %Y %H:%M IST"), fetch=fetch, lists_tried=tried,
               first_day=min(ind_by_day).isoformat() if ind_by_day else None,
               last_day=max(ind_by_day).isoformat() if ind_by_day else None,
               stocks_per_day=round(statistics.fmean(len(v) for v in ind_by_day.values())) if ind_by_day else 0,
               settings={k: (v.strftime("%H:%M") if isinstance(v, dt.time) else v) for k, v in CFG.items()}, entries={})
    for kind in "ABC":
        for cost in (0.001, 0.0024):
            cfg = dict(CFG, cost_round_trip=cost)
            trades, rows = [], []
            for day, ind in ind_by_day.items():
                tr, row = replay_day(day, ind, step_min, cfg, kind)
                trades += tr
                rows.append(row)
            key = f"{kind}@{cost * 100:.2f}%"
            res["entries"][key] = dict(summary=summarise(trades, rows, cfg), days=rows, trades=trades if cost == 0.001 else None)
            s = res["entries"][key]["summary"]
            log(f"{key}: {inr(s['total'])} ({s['ret']}%), {s['trades']} trades, win {s['win_rate']}%, PF {s['pf']}")
    try:
        nb = {b[0].date(): b[4] for b in chart("^NSEI", "1d", rng="6mo")}
        a, b = dt.date.fromisoformat(res["first_day"]), dt.date.fromisoformat(res["last_day"])
        res["nifty_pct"] = round((nb[b] / prev_close(nb, a) - 1) * 100, 2)
    except Exception:                                  # noqa: BLE001
        res["nifty_pct"] = None
    return res


NAMES = {"A": "A  v3 rules, stop at 15-min low", "B": "B  9:15-9:30 range breakout", "C": "C  VWAP pullback"}


def markdown(res):
    L = [f"# EDITH v4 backtest ({res['interval']} candles)", "",
         f"Run {res['run_at']}. {res['first_day']} to {res['last_day']}; about {res['stocks_per_day']} tradable stocks a day. "
         f"NIFTY 50 over the same days: {res.get('nifty_pct')}%.", "", res["fetch"], "",
         "| Entry | Costs | P&L | Trades | Win rate | Avg win / loss | Profit factor | Days at +1,000 / -500 | Best 3 days' share | Biggest drop |",
         "|---|---|---|---|---|---|---|---|---|---|"]
    for key, e in res["entries"].items():
        s = e["summary"]
        k, c = key.split("@")
        L.append(f"| {NAMES[k]} | {c} | {inr(s['total'])} ({s['ret']}%) | {s['trades']} | {s['win_rate']}% | "
                 f"{inr(s['avg_win'])} / {inr(s['avg_loss'])} | {s['pf']} | {s['cap_profit']} / {s['cap_loss']} | "
                 f"{s['top3_share'] if s['top3_share'] is not None else '-'}% | {s['mdd']}% |")
    L += ["", "## How trades ended (0.10% costs)", ""]
    for key, e in res["entries"].items():
        if key.endswith("0.10%"):
            L.append(f"- {NAMES[key[0]]}: " + ", ".join(f"{k} {v[0]} ({inr(v[1])})" for k, v in
                                                       sorted(e["summary"]["exits"].items(), key=lambda kv: -kv[1][0])))
    L += ["", "Paper test on past prices only. Not investment advice."]
    return "\n".join(L) + "\n"


# ------------------------------------------------------------------------------------------------
# Feed test (market hours)
# ------------------------------------------------------------------------------------------------
def feedtest(rounds=5, workers=8):
    out = {"run_at": dt.datetime.now(IST).strftime("%d %b %Y %H:%M IST")}
    syms, src, tried = universe()
    out["list"], out["lists_tried"] = src, tried
    dly, dfail = load_daily(syms, workers)
    today = dt.datetime.now(IST).date()
    liquid = [s for s, d in dly.items() if liquid_on(d, today, CFG)]
    out["daily"] = f"{len(dly)} stocks with daily data ({len(dfail)} failed); {len(liquid)} liquid today"
    log(out["daily"])

    def one(sym):
        bars = chart(sym + ".NS", "1m", rng="1d")
        return sym, bars

    out["rounds"] = []
    for r in range(rounds):
        t0, ok, errs, lags = time.time(), 0, {}, []
        now = dt.datetime.now(IST)
        with cf.ThreadPoolExecutor(workers) as ex:
            for f in cf.as_completed([ex.submit(one, s) for s in liquid]):
                try:
                    s, b = f.result()
                    ok += 1
                    if b:
                        lags.append((now - b[-1][0]).total_seconds() / 60)
                except Exception as e:                 # noqa: BLE001
                    k = str(e)[-60:]
                    errs[k] = errs.get(k, 0) + 1
        took = time.time() - t0
        row = dict(at=now.strftime("%H:%M:%S"), stocks=len(liquid), ok=ok, seconds=round(took, 1),
                   median_lag_min=round(statistics.median(lags), 1) if lags else None,
                   fresh_within_3min=round(sum(x <= 3 for x in lags) / len(lags) * 100) if lags else None,
                   errors=dict(sorted(errs.items(), key=lambda kv: -kv[1])[:3]))
        out["rounds"].append(row)
        log(json.dumps(row))
        if r < rounds - 1:
            time.sleep(max(1, 60 - took))
    # other scanner sources, once each
    other = {}
    try:
        req = urllib.request.Request("https://www.nseindia.com", headers={"User-Agent": "Mozilla/5.0"})
        op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor())
        op.open(req, timeout=15).read()
        j = op.open(urllib.request.Request("https://www.nseindia.com/api/live-analysis-variations?index=gainers",
                                           headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.nseindia.com/"}), timeout=15).read()
        other["NSE live gainers"] = f"reachable ({len(j)} bytes)"
    except Exception as e:                             # noqa: BLE001
        other["NSE live gainers"] = f"not reachable: {str(e)[:80]}"
    try:
        b = http_get("https://query1.finance.yahoo.com/v8/finance/spark?symbols=RELIANCE.NS,TCS.NS,INFY.NS&range=1d&interval=1m")
        j = json.loads(b)
        k = list(j)[0] if isinstance(j, dict) else None
        other["Yahoo spark (batch)"] = f"reachable; keys {list(j)[:3]}"
    except Exception as e:                             # noqa: BLE001
        other["Yahoo spark (batch)"] = f"not reachable: {str(e)[:80]}"
    out["other_sources"] = other
    return out


def feed_md(o):
    L = [f"# EDITH v4 feed test ({o['run_at']})", "", f"Stock list: {o['list']}. {o['daily']}.", "",
         "Every liquid stock's 1-minute candles fetched from Yahoo, once a minute:", "",
         "| Time | Stocks | Fetched | Seconds | Median age of last candle | Fresh (<=3 min) | Errors |", "|---|---|---|---|---|---|---|"]
    for r in o["rounds"]:
        L.append(f"| {r['at']} | {r['stocks']} | {r['ok']} | {r['seconds']} | {r['median_lag_min']} min | {r['fresh_within_3min']}% | "
                 f"{'; '.join(f'{k} x{v}' for k, v in r['errors'].items()) or 'none'} |")
    L += ["", "Other scanner sources: " + "; ".join(f"{k}: {v}" for k, v in o["other_sources"].items()),
          "", "Lists tried before the one used: " + ("; ".join(o["lists_tried"]) or "none")]
    return "\n".join(L) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["feedtest", "backtest"], default="backtest")
    ap.add_argument("--interval", choices=["1m", "5m"], default="5m")
    a = ap.parse_args(argv)
    OUT.mkdir(parents=True, exist_ok=True)
    if a.mode == "feedtest":
        o = feedtest()
        (OUT / "v4_feedtest.json").write_text(json.dumps(o, indent=1))
        md = feed_md(o)
        (OUT / "v4_feedtest.md").write_text(md)
    else:
        o = backtest(a.interval)
        (OUT / f"v4_{a.interval}.json").write_text(json.dumps(o, indent=1))
        md = markdown(o)
        (OUT / f"v4_{a.interval}.md").write_text(md)
    print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
