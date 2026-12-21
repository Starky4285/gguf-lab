"""Intraday backtest: variants of Friday (one all-in trade a day) and of EDITH (several small trades a day).

    python -m engine.intraday_bt            about the last 59 sessions of Yahoo's 5-minute candles

Stocks: the watchlist plus the NIFTY 500, on days when they traded enough (20-session average turnover).
Fills: a breakout buys at the range high (or at the candle's open if it opens above it); a stop sells at the
stop, or at the open if the candle opens below it; a candle that touches both stop and target counts as a
stop; everything still held is sold at 15:15. News filters cannot be replayed, so they are left out.

Pass mark for going live on paper: profit at both cost levels, profit factor 1.2 or more, at least 30
trades, and not more than half of the profit from the best 3 days. About 59 sessions is a short test.

Report: docs/data/backtest/intraday.md and intraday.json
"""
import datetime as dt
import json
import statistics
import sys
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

from . import news_finder as nf
from . import universe
from .config import DATA, IST, WATCHLIST_CSV
from .friday import score as friday_score
from .prices import chart
from .signals import analyse
from .util import save, stamp

OUT = DATA / "backtest"
COSTS = (0.0010, 0.0020)                  # round trip: realistic intraday charges, and the same with slippage
T = dt.time


def log(m):
    print(m, flush=True)


def five_min(ticker):
    """{date: [(time, o, h, l, c, v)]} from Yahoo's 5-minute candles (about 59 sessions)."""
    for host in ("query1", "query2"):
        url = (f"https://{host}.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(ticker, safe='')}"
               f"?range=59d&interval=5m&includePrePost=false")
        try:
            res = json.loads(nf.http_get(url, tries=2).decode("utf-8"))["chart"]["result"][0]
            q = res["indicators"]["quote"][0]
            out = {}
            for i, t in enumerate(res.get("timestamp") or []):
                c = q["close"][i]
                if c is None:
                    continue
                d = dt.datetime.fromtimestamp(t, IST)
                o, h, l, v = q["open"][i] or c, q["high"][i] or c, q["low"][i] or c, q["volume"][i] or 0
                out.setdefault(d.date().isoformat(), []).append((d.time(), o, max(h, o, c), min(l, o, c), c, v))
            return out
        except Exception:                              # noqa: BLE001
            continue
    return None


def load_all(tickers, workers=6):
    def one(t):
        try:
            return t, five_min(t), chart(t, "2y")["bars"]
        except Exception:                              # noqa: BLE001
            return t, None, None
    out = {}
    with ThreadPoolExecutor(workers) as ex:
        for t, m, d in ex.map(one, tickers):
            if m and d and len(d) > 220:
                out[t] = (m, d)
    return out


# ------------------------------------------------------------------------------------------------
# One stock, one day
# ------------------------------------------------------------------------------------------------
def orb_trade(bars, or_end=T(9, 45), until=T(11, 0), stop="pct", stop_pct=0.01, target_pct=0.02, target_r=None,
              breakeven=0.01, low_first_skips=True, exit_at=T(15, 15)):
    """Opening-range breakout on one day's candles. Returns None or a dict with entry, exit and the gross return."""
    rng = [b for b in bars if b[0] < or_end]
    if len(rng) < 2:
        return None
    hi, lo = max(b[2] for b in rng), min(b[3] for b in rng)
    entry = stop_px = target = None
    t_in = None
    for b in bars:
        t, o, h, l, c, _ = b
        if t < or_end:
            continue
        if entry is None:
            if t >= until:
                return None
            if low_first_skips and l < lo and h <= hi:
                return None
            if h > hi:
                entry, t_in = max(o, hi * 1.0005), t
                stop_px = lo if stop == "orlow" else entry * (1 - stop_pct)
                risk = entry - stop_px
                if risk <= 0:
                    return None
                target = entry + target_r * risk if target_r else entry * (1 + target_pct) if target_pct else None
                if c <= stop_px:                            # the buy candle itself closed under the stop
                    return {"in": t_in, "out": t, "entry": entry, "exit": stop_px, "stop0": stop_px, "why": "stop"}
            continue
        if t >= exit_at:
            return {"in": t_in, "out": t, "entry": entry, "exit": o, "stop0": entry - risk, "why": "close"}
        if o <= stop_px:
            return {"in": t_in, "out": t, "entry": entry, "exit": o, "stop0": entry - risk, "why": "stop"}
        if l <= stop_px:
            return {"in": t_in, "out": t, "entry": entry, "exit": stop_px, "stop0": entry - risk, "why": "stop"}
        if target and h >= target:
            return {"in": t_in, "out": t, "entry": entry, "exit": max(o, target), "stop0": entry - risk, "why": "target"}
        if breakeven and h >= entry * (1 + breakeven) and stop_px < entry:
            stop_px = entry
    if entry is None:
        return None
    return {"in": t_in, "out": bars[-1][0], "entry": entry, "exit": bars[-1][4], "stop0": entry - risk, "why": "close"}


class Day:
    """What is known about one stock on one day before and during the session."""
    __slots__ = ("sym", "bars", "prev_close", "turn", "score", "gap", "or_relvol", "uptrend")


def prepare(data, days):
    """{day: [Day]} for stocks liquid on that day."""
    out = {d: [] for d in days}
    for tk, (mins, daily) in data.items():
        dates = [b[0] for b in daily]
        idx = {d: i for i, d in enumerate(dates)}
        orv = {d: sum(b[5] for b in bars if b[0] < T(9, 45)) for d, bars in mins.items()}
        mdays = sorted(mins)
        for d in days:
            i = idx.get(d)
            if i is None or i < 210 or d not in mins or len(mins[d]) < 30:
                continue
            hist = daily[:i]                                # finished candles before the day
            turn = sum(b[4] * b[5] for b in hist[-20:]) / 20
            if turn < 25e7 or hist[-1][4] < 50:
                continue
            x = Day()
            x.sym, x.bars, x.prev_close, x.turn = tk.replace(".NS", "").replace(".BO", ""), mins[d], hist[-1][4], turn
            a = analyse(x.sym, hist)
            x.score = friday_score(a)[0] if a and a["buy"] else None
            x.uptrend = bool(a and a["ema50"] and a["close"] > a["ema50"] and a["close"] >= 0.95 * max(b[4] for b in hist[-55:]))
            x.gap = mins[d][0][1] / x.prev_close - 1
            prior = [orv[p] for p in mdays if p < d][-10:]
            avg = statistics.fmean(prior) if len(prior) >= 5 else None
            x.or_relvol = orv[d] / avg if avg else None
            out[d].append(x)
    return out


# ------------------------------------------------------------------------------------------------
# Friday: one all-in trade a day
# ------------------------------------------------------------------------------------------------
def friday_run(prep, nifty_ok, cost, pick="signal", need_nifty=False, **kw):
    rows = []
    for d in sorted(prep):
        xs = prep[d]
        if need_nifty and not nifty_ok.get(d, True):
            continue
        if pick == "signal":
            c = sorted([x for x in xs if x.score is not None and x.score >= 60 and x.turn >= 80e7], key=lambda x: (-x.score, -x.turn))[:1]
        elif pick == "signal3":
            c = sorted([x for x in xs if x.score is not None and x.score >= 60 and x.turn >= 80e7], key=lambda x: (-x.score, -x.turn))[:3]
        else:                                               # "inplay": today's busiest gainer at 9:45
            c = sorted([x for x in xs if x.turn >= 80e7 and x.or_relvol and x.or_relvol >= 2 and 0.005 <= x.gap <= 0.06
                        and x.bars[5][4] > x.prev_close * 1.01 if len(x.bars) > 5], key=lambda x: -x.or_relvol)[:1 if pick == "inplay" else 3]
        best = None
        for x in c:
            t = orb_trade(x.bars, **kw)
            if t and (best is None or t["in"] < best[1]["in"]):
                best = (x, t)
        if best:
            x, t = best
            rows.append({"day": d, "sym": x.sym, "ret": t["exit"] / t["entry"] - 1 - cost, "why": t["why"]})
    return rows


def edith_run(prep, nifty_ok, cost, need_nifty=False, uptrend=False, risk=250.0, max_pos=2, cap=100_000.0,
              day_profit=1000.0, day_loss=500.0, min_relvol=1.5, **kw):
    rows = []
    for d in sorted(prep):
        if need_nifty and not nifty_ok.get(d, True):
            continue
        cands = []
        for x in prep[d]:
            if not x.or_relvol or x.or_relvol < min_relvol or not (0.005 <= x.bars[2][4] / x.prev_close - 1 <= 0.06):
                continue
            if uptrend and not x.uptrend:
                continue
            t = orb_trade(x.bars, stop="orlow", breakeven=None, low_first_skips=False, **kw)
            if not t:
                continue
            dist = 1 - t["stop0"] / t["entry"]
            if not 0.003 <= dist <= 0.025:
                continue
            qty = int(min(risk / (t["entry"] - t["stop0"]), cap / max_pos / t["entry"]))
            if qty < 1:
                continue
            pnl = qty * (t["exit"] - t["entry"]) - qty * t["entry"] * cost
            cands.append((t["in"], -x.or_relvol, x.sym, t, pnl))
        cands.sort()
        open_, booked = [], []
        for t_in, _, sym, t, pnl in cands:
            realised = sum(p for out_t, p in booked if out_t <= t_in)
            if realised >= day_profit or realised <= -day_loss:
                break
            open_ = [o for o in open_ if o > t_in]
            if len(open_) >= max_pos:
                continue
            open_.append(t["out"])
            booked.append((t["out"], pnl))
            rows.append({"day": d, "sym": sym, "pnl": pnl, "why": t["why"]})
    return rows


# ------------------------------------------------------------------------------------------------
def summarise(rows, days, compound):
    if not rows:
        return {"trades": 0, "total_pct": 0.0, "pass_part": False}
    by_day = {}
    for r in rows:
        by_day[r["day"]] = by_day.get(r["day"], 0.0) + (r["ret"] if compound else r["pnl"])
    vals = [r["ret"] if compound else r["pnl"] for r in rows]
    wins, losses = [v for v in vals if v > 0], [v for v in vals if v <= 0]
    if compound:
        eq, peak, dd = 1.0, 1.0, 0.0
        for d in days:
            eq *= 1 + by_day.get(d, 0.0)
            peak = max(peak, eq)
            dd = max(dd, 1 - eq / peak)
        total = 100 * (eq - 1)
    else:
        eq, peak, dd = 0.0, 0.0, 0.0
        for d in days:
            eq += by_day.get(d, 0.0)
            peak = max(peak, eq)
            dd = max(dd, (peak - eq) / 1000)            # % of Rs 1 lakh
        total = eq / 1000
    pf = sum(wins) / -sum(losses) if losses and sum(losses) < 0 else None
    gain = sum(by_day.values())
    top3 = sum(sorted(by_day.values(), reverse=True)[:3])
    share = round(100 * top3 / gain) if gain > 0 else None
    return {"trades": len(rows), "days_traded": len(by_day), "total_pct": round(total, 2), "win_pct": round(100 * len(wins) / len(rows)),
            "profit_factor": round(pf, 2) if pf else None, "max_drop_pct": round(100 * dd if compound else dd, 2),
            "best3_share_pct": share,
            "pass_part": bool(total > 0 and pf and pf >= 1.2 and len(rows) >= 30 and share is not None and share <= 50)}


FRIDAY = [
    ("F0 Friday as it is: yesterday's best signal, 30-min range, +2% / -1%", dict(pick="signal")),
    ("F1 Same pick, +3% target", dict(pick="signal", target_pct=0.03)),
    ("F2 Same pick, no target: stop at the range low, hold to 3:15", dict(pick="signal", stop="orlow", target_pct=None, breakeven=None)),
    ("F3 Same pick, 15-min range (9:15-9:30)", dict(pick="signal", or_end=T(9, 30))),
    ("F4 First of yesterday's top 3 signals to break out", dict(pick="signal3")),
    ("F5 Today's busiest gainer at 9:45 (gap up, 2x opening volume), +2% / -1%", dict(pick="inplay")),
    ("F6 Today's busiest gainer, stop at the range low, hold to 3:15", dict(pick="inplay", stop="orlow", target_pct=None, breakeven=None)),
    ("F7 First of today's 3 busiest gainers, stop at the range low, hold to 3:15", dict(pick="inplay3", stop="orlow", target_pct=None, breakeven=None)),
    ("F8 As F6, only when NIFTY is above its open at 9:45", dict(pick="inplay", stop="orlow", target_pct=None, breakeven=None, need_nifty=True)),
]
EDITH = [
    ("E0 EDITH v4-B: 15-min range breakout, target 2x risk, buys to 2:30", dict(or_end=T(9, 30), until=T(14, 30), target_pct=None, target_r=2.0)),
    ("E1 No target: hold to 3:15", dict(or_end=T(9, 30), until=T(14, 30), target_pct=None)),
    ("E2 Buys before 11:00 only, target 2x risk", dict(or_end=T(9, 30), until=T(11, 0), target_pct=None, target_r=2.0)),
    ("E3 Buys before 11:00, no target", dict(or_end=T(9, 30), until=T(11, 0), target_pct=None)),
    ("E4 As E3, only stocks in a daily uptrend near their 55-day high", dict(or_end=T(9, 30), until=T(11, 0), target_pct=None, uptrend=True)),
    ("E5 As E3, only when NIFTY is above its open at 9:45", dict(or_end=T(9, 30), until=T(11, 0), target_pct=None, need_nifty=True)),
    ("E6 As E3 with a 30-min range", dict(or_end=T(9, 45), until=T(11, 0), target_pct=None)),
    ("E7 As E3, opening volume 3x normal or more", dict(or_end=T(9, 30), until=T(11, 0), target_pct=None, min_relvol=3.0)),
]


def main(argv=None):
    wl = [s for s in nf.load_watchlist(WATCHLIST_CSV, set(), include_inactive=False) if s.type == "stock"]
    tick = [s.yahoo for s in wl] + [s.yahoo for s in universe.extra_stocks(wl)]
    log(f"Downloading 5-minute and daily candles for {len(tick)} stocks")
    data = load_all(tick)
    nmin = five_min("^NSEI") or {}
    days = sorted(nmin)[10:]                               # the first 10 sessions only set normal opening volume
    nifty_ok = {d: (b[5][4] > b[0][1] if len(b) > 5 else True) for d, b in nmin.items()}
    log(f"{len(data)} stocks loaded, {len(days)} sessions {days[0]} to {days[-1]}")
    prep = prepare(data, days)
    n0, n1 = nmin[days[0]][0][1], nmin[days[-1]][-1][4]
    res = {"generated": stamp(), "from": days[0], "to": days[-1], "sessions": len(days), "stocks": len(data),
           "nifty_pct": round(100 * (n1 / n0 - 1), 2), "friday": [], "edith": []}
    for name, kw in FRIDAY:
        r = [summarise(friday_run(prep, nifty_ok, c, **kw), days, True) for c in COSTS]
        res["friday"].append({"name": name, "low": r[0], "high": r[1], "passed": r[0]["pass_part"] and r[1]["pass_part"]})
        log(f"{name}: {r[0]['total_pct']}% / {r[1]['total_pct']}%")
    for name, kw in EDITH:
        r = [summarise(edith_run(prep, nifty_ok, c, **kw), days, False) for c in COSTS]
        res["edith"].append({"name": name, "low": r[0], "high": r[1], "passed": r[0]["pass_part"] and r[1]["pass_part"]})
        log(f"{name}: {r[0]['total_pct']}% / {r[1]['total_pct']}%")
    L = ["# Intraday backtest: Friday and EDITH variants", "",
         f"Run {stamp()[:16].replace('T', ' ')} IST. {res['sessions']} sessions, {res['from']} to {res['to']}, {res['stocks']} stocks, "
         f"Yahoo 5-minute candles. NIFTY 50 over the same days: {res['nifty_pct']:+.2f}%.", "",
         "Each row is a Rs 1 lakh account. Costs are per round trip: 0.10% (charges) and 0.20% (charges plus slippage). "
         "Pass = profit at both costs, profit factor 1.2+, 30+ trades, and at most half the profit from the best 3 days. "
         "News filters cannot be replayed and are left out. This is a short test: a pass means worth trying on paper, nothing more.", ""]
    for key, title in (("friday", "Friday: one trade a day with all its cash"), ("edith", "EDITH: up to 2 positions, Rs 250 risk a trade, stops for the day at +Rs 1,000 or -Rs 500")):
        L += [f"## {title}", "", "| Variant | Return at 0.10% | at 0.20% | Trades | Win rate | Profit factor | Biggest drop | Best 3 days' share | Pass |", "|---|---|---|---|---|---|---|---|---|"]
        for row in res[key]:
            a, b = row["low"], row["high"]
            L.append(f"| {row['name']} | {a['total_pct']:+.2f}% | {b['total_pct']:+.2f}% | {a['trades']} | {a.get('win_pct', '')}% | "
                     f"{a.get('profit_factor') or ''} | {a.get('max_drop_pct', '')}% | {str(a.get('best3_share_pct')) + '%' if a.get('best3_share_pct') is not None else ''} | {'YES' if row['passed'] else 'no'} |")
        L.append("")
    L.append("Paper test on past prices only. Not investment advice.")
    OUT.mkdir(parents=True, exist_ok=True)
    save(OUT / "intraday.json", res)
    (OUT / "intraday.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    log("Report written")


if __name__ == "__main__":
    sys.exit(main())
