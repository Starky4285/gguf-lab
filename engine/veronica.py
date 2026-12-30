"""Veronica: a model picks the 5 stocks it expects to do best over the next 5 sessions.

After every close a model (gradient boosted trees, engine/models/) scores every liquid NSE stock: 20-session turnover of
VERONICA_MIN_TURNOVER or more and a price of VERONICA_MIN_PRICE or more, about 500 stocks, most of them outside the other
bots' list. The VERONICA_BUYS best scores it does not already hold are bought at the next open with 1/VERONICA_SLOTS of
the account each, and every holding is sold at the open after VERONICA_HOLD sessions, win or lose. No stop-loss, no
target, no market filter and no news check: that is how it was tested, and the test is what this account repeats.

The model looks only at prices, volumes and results dates (how jumpy a stock is, its recent moves, how far it is from
its 52-week high, the market's own mood). It was trained on NSE's daily price files of every stock since 2012 to rank
stocks by their gain over 5 sessions from the next open, measured against the average liquid stock on the same day.

Past-data test of 30 Dec 2026 (engine/nextday_check.py, numbers in nextday-test/): +120% in 2018-22 and +328% in 2023-26
against NIFTY's +72% and +40%, but in 2018-22 it fell behind NIFTY with double charges, with later buys, and without
its best year. This paper account is the real test.

The heavy libraries (numpy, pandas, lightgbm) are only needed by this bot's end-of-day step, so they are installed on
first use and not for every 30-minute price run.
"""
import csv
import datetime as dt
import io
import json
import subprocess
import sys
import zipfile
from pathlib import Path

from . import news_finder as nf
from .config import (COST_PCT, DATA, VERONICA_BUYS, VERONICA_HOLD, VERONICA_MIN_PRICE, VERONICA_MIN_TURNOVER, VERONICA_SLOTS)
from .util import load, now, save, stamp

MODELS = Path(__file__).resolve().parent / "models"
LIST = DATA / "veronica_universe.json"      # stocks that traded VERONICA_MIN_TURNOVER or more on some recent day
NEEDS = Path(__file__).resolve().parent / "veronica-requirements.txt"
TAG = "VER"                                 # the `lists` value of a stock only Veronica trades
ARCH = "https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{:%Y%m%d}_F_0000.csv.zip"
KEEP_DAYS = 35                              # calendar days: a little more than 20 sessions


def libraries():
    """numpy, pandas and lightgbm, installed on first use."""
    try:
        import lightgbm, numpy, pandas                   # noqa: F401, E401
    except ImportError:
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-r", str(NEEDS)], check=True, timeout=600)
    import lightgbm
    import numpy
    import pandas
    return numpy, pandas, lightgbm


# -- what the model sees ---------------------------------------------------------------------------
def features(o, h, l, c, v, raw, nc, meet, min_turnover):                 # noqa: E741
    """The model's inputs for every day and stock. o..v: split-adjusted candles as DataFrames (days x stocks), raw: the
    price as it was quoted that day, nc: NIFTY closes, meet: True where a board meets on results that day, min_turnover:
    one number or one per day. Used unchanged by the past-data test (engine/nextday_bt.py) and by the live bot."""
    import numpy as np
    import pandas as pd
    T, K = c.shape
    pc = c.shift(1)
    r = c / pc - 1
    turn = (c * v).rolling(20, min_periods=15).mean()
    ok = (turn.ge(pd.Series(np.broadcast_to(np.asarray(min_turnover, float), (T,)).copy()), axis=0) & pd.DataFrame(raw >= VERONICA_MIN_PRICE) & c.shift(60).notna()).values
    tr = np.maximum(h - l, np.maximum((h - pc).abs(), (l - pc).abs()))
    atr = tr.rolling(14, min_periods=10).mean() / c
    vx = v / v.shift(1).rolling(20, min_periods=15).mean()
    F = {f"r{n}": c / c.shift(n) - 1 for n in (1, 2, 3, 5, 10, 20, 60, 126, 252)}
    F |= {"gap": o / pc - 1, "body": c / o - 1, "range": (h - l) / c, "where": (c - l) / (h - l).where(h > l), "atr": atr, "volx": vx,
          "volx5": v.rolling(5).mean() / v.rolling(60, min_periods=40).mean(), "logturn": np.log(turn.where(turn > 0)), "price": pd.DataFrame(np.log(raw)),
          "quiet": tr.rolling(5).mean() / tr.rolling(60, min_periods=40).mean(), "high52": c / h.rolling(252, min_periods=60).max() - 1,
          "low52": c / l.rolling(252, min_periods=60).min() - 1, "high20": c / h.rolling(20).max() - 1, "vol20": r.rolling(20).std(), "vol60": r.rolling(60, min_periods=40).std(),
          "jumps60": (r > 0.05).rolling(60).sum(), "drops60": (r < -0.05).rolling(60).sum(), "max20": r.rolling(20).max(), "skew60": r.rolling(60, min_periods=40).skew(),
          "night20": (o / pc - 1).rolling(20).mean(), "day20": (c / o - 1).rolling(20).mean(), "e20": c / c.ewm(span=20).mean() - 1, "e50": c / c.ewm(span=50).mean() - 1}
    m = np.asarray(meet, bool)
    lead = lambda n: np.vstack([m[n:], np.zeros((n, K), bool)])           # noqa: E731
    F["res_today"], F["res_next"] = pd.DataFrame(m.astype(float)), pd.DataFrame(lead(1).astype(float))
    F["res_3"] = pd.DataFrame((lead(1) | lead(2) | lead(3)).astype(float))
    r1 = r.where(pd.DataFrame(ok))
    wide = lambda a: pd.DataFrame(np.repeat(np.asarray(a, float)[:, None], K, 1))      # noqa: E731
    ns = pd.Series(np.asarray(nc, float))
    F |= {"mkt1": wide(ns / ns.shift(1) - 1), "mkt20": wide(ns / ns.shift(20) - 1), "mktvol": wide((ns / ns.shift(1) - 1).rolling(20).std()), "breadth": wide((r1 > 0).sum(axis=1) / r1.notna().sum(axis=1))}
    for q in ("r1", "r5", "r20", "r126", "atr", "volx", "high52"):
        F["rank_" + q] = F[q].where(pd.DataFrame(ok)).rank(axis=1, pct=True)
    return F, ok, dict(pc=pc, r=r, turn=turn, atr=atr, m=m, lead=lead, wide=wide)


# -- the stock list --------------------------------------------------------------------------------
def day_file(d, fetch=None):
    """NSE's price file of one day: [(symbol, name, turnover in rupees)] for shares (no funds or bonds)."""
    z = zipfile.ZipFile(io.BytesIO((fetch or nf.http_get)(ARCH.format(d), tries=2, timeout=40)))
    out = []
    for r in csv.DictReader(io.StringIO(z.read(z.namelist()[0]).decode("utf-8", "replace"))):
        if (r.get("SctySrs") or "").strip() in ("EQ", "BE", "BZ") and not (r.get("ISIN") or "").startswith("INF"):
            try:
                out.append((r["TckrSymb"].strip(), (r.get("FinInstrmNm") or "").strip(), float(r["ClsPric"]) * float(r["TtlTradgVol"])))
            except (KeyError, ValueError):
                pass
    return out


def refresh_list(day: str, fetch=None, log=print) -> dict:
    """Bring the list up to the session before `day` (NSE publishes a day's file in the evening, after the bot has
    run). A stock whose 20-session average is VERONICA_MIN_TURNOVER or more must have traded that much on at least one
    of those days, so every such stock is on the list."""
    box = load(LIST, {"stocks": {}, "read": []})
    read, end = set(box.get("read") or []), dt.date.fromisoformat(day)
    since = max([dt.date.fromisoformat(x) for x in read] + [end - dt.timedelta(days=12)])
    d, got, failed = since + dt.timedelta(days=1), 0, 0
    while d < end:
        if d.weekday() < 5:
            try:
                for sym, name, value in day_file(d, fetch):
                    if value >= VERONICA_MIN_TURNOVER:
                        box["stocks"][sym] = {"last": d.isoformat(), "name": name or (box["stocks"].get(sym) or {}).get("name") or sym}
                read.add(d.isoformat())
                got += 1
            except Exception as e:                       # noqa: BLE001 - a holiday has no file; an outage keeps the saved list
                failed += "404" not in str(e)
        d += dt.timedelta(days=1)
    cut = (end - dt.timedelta(days=KEEP_DAYS)).isoformat()
    box["stocks"] = {s: x for s, x in sorted(box["stocks"].items()) if x["last"] >= cut}
    box.update(read=sorted(read)[-30:], updated=stamp())
    if got:
        save(LIST, box)
    log(f"Veronica's list: {len(box['stocks'])} stocks, {got} new price file(s), {failed} failed")
    return box


def names() -> dict:
    return {s: x.get("name") or s for s, x in (load(LIST, {}).get("stocks") or {}).items()}


def results_days(day: str, fetch_json=None) -> dict:
    """{symbol: {dates}} of board meetings on results around `day`, from the weekend before to a week later (NSE). Empty if NSE cannot be reached:
    the model then scores as if no results were due."""
    from .calls import NSE, Nse
    a = dt.date.fromisoformat(day) - dt.timedelta(days=4)
    b = a + dt.timedelta(days=12)
    url = f"{NSE}/api/corporate-board-meetings?index=equities&from_date={a:%d-%m-%Y}&to_date={b:%d-%m-%Y}"
    rows = fetch_json(url) if fetch_json else json.loads(Nse().get(url).decode("utf-8", "replace"))
    rows = (rows.get("data") if isinstance(rows, dict) else rows) or []
    out = {}
    for r in rows:
        try:
            d = dt.datetime.strptime((r.get("bm_date") or "").strip().title(), "%d-%b-%Y").date().isoformat()
        except ValueError:
            continue
        if "result" in f"{r.get('bm_purpose')} {r.get('bm_desc')}".lower() and r.get("bm_symbol"):
            out.setdefault(r["bm_symbol"], set()).add(d)
    return out


# -- scoring ---------------------------------------------------------------------------------------
def repair(sym, bars):
    """Yahoo sometimes leaves a split or bonus unadjusted, which looks like a one-day crash."""
    from .lineup_bt import clean
    return clean(sym, bars)


def score(bars_by_sym: dict, bench_bars: list, meetings: dict, model_dir=MODELS) -> dict:
    """{"day", "scores": {symbol: score}, "count"}: the model's score for every stock that is liquid on the last
    day of `bench_bars`. All candles must be finished sessions."""
    np, pd, lgb = libraries()
    days = [b[0] for b in bench_bars]
    ix, syms = {d: i for i, d in enumerate(days)}, sorted(bars_by_sym)
    T, K = len(days), len(syms)
    A = np.full((5, T, K), np.nan)
    for k, s in enumerate(syms):
        for b in repair(s, bars_by_sym[s]):
            if b[0] in ix and b[2] > 0 and b[5] > 0:
                A[:, ix[b[0]], k] = b[1:6]
    o, h, l, c, v = (pd.DataFrame(a) for a in A)        # noqa: E741
    raw = A[3].copy()                                   # only the last day is scored, and its price needs no adjusting
    # A board meeting counts for the first session on or after its date, as in the training data. The next three
    # sessions are taken to be the next three weekdays.
    grid, d = list(days), dt.date.fromisoformat(days[-1])
    while len(grid) < T + 3:
        d += dt.timedelta(days=1)
        if d.weekday() < 5:
            grid.append(d.isoformat())
    m = np.zeros((T + 3, K), bool)
    for k, s in enumerate(syms):
        for d in meetings.get(s) or ():
            i = int(np.searchsorted(grid, d))
            if i < T + 3:
                m[i, k] = True
    # pad three empty future days so "results in the next 3 sessions" can be seen from the last day
    pad = lambda q: pd.concat([q, pd.DataFrame(np.nan, index=range(T, T + 3), columns=q.columns)])      # noqa: E731
    F, ok, x = features(pad(o), pad(h), pad(l), pad(c), pad(v), np.vstack([raw, np.full((3, K), np.nan)]),
                        np.r_[[b[4] for b in bench_bars], [np.nan] * 3], m, VERONICA_MIN_TURNOVER)
    t = T - 1
    live = ok[t] & ~np.isnan(x["atr"].values[t])
    files = sorted(Path(model_dir).glob("veronica-*.txt"))
    if not files:
        raise RuntimeError("no model files in engine/models")
    total = np.zeros(K)
    for f in files:
        b = lgb.Booster(model_file=str(f))
        X = np.column_stack([np.asarray(F[n], np.float32)[t] for n in b.feature_name()])
        total += b.predict(X)
    total /= len(files)
    return {"day": days[t], "count": int(live.sum()), "models": len(files),
            "scores": {s: float(total[k]) for k, s in enumerate(syms) if live[k]},
            "facts": {s: {"atr": float(x["atr"].values[t, k]), "r5": float(F["r5"].values[t, k]), "r20": float(F["r20"].values[t, k]), "high52": float(F["high52"].values[t, k]),
                          "turn": float(x["turn"].values[t, k])} for k, s in enumerate(syms) if live[k]}}


# -- orders ----------------------------------------------------------------------------------------
def sell_due(book, day: str) -> list:
    """Queue the sale of every holding that has had its VERONICA_HOLD sessions. `pos["days"]` must be up to date (the
    end-of-day run sets it). Done before anything that can fail, so a sale never waits for the model."""
    st = book.a.setdefault("state", {})
    if (st.get("sold_day") or "") >= day:
        return st.get("sold") or []
    selling = {o["symbol"] for o in book.open_orders() if o["side"] == "SELL"}
    sold = []
    for sym, p in book.a["positions"].items():
        if sym not in selling and (p.get("days") or 0) >= VERONICA_HOLD - 1:      # bought at an open, so the day of the buy is session 1
            book.add_order(sym, "SELL", qty=p["qty"], source="bot", note=f"Sold after {VERONICA_HOLD} sessions, as planned")
            sold.append(sym)
    st.update(sold_day=day, sold=sold)
    return sold


def trade(book, result: dict, closes: dict, log=print) -> dict:
    """Queue the buys of the best scores (after sell_due). Returns what it did."""
    day, a = result["day"], book.a
    st = a.setdefault("state", {})
    if (st.get("day") or "") >= day:
        return {}
    pos = a["positions"]
    sold = sell_due(book, day)
    selling = {o["symbol"] for o in book.open_orders() if o["side"] == "SELL"}
    buying = {o["symbol"] for o in book.open_orders() if o["side"] == "BUY"}
    equity = a["cash"] + sum((closes.get(s) or p.get("ltp") or p["avg"]) * p["qty"] for s, p in pos.items())
    amount = round(0.98 * equity / VERONICA_SLOTS / (1 + COST_PCT), 2)   # a little room for a higher open
    places = VERONICA_SLOTS - len([s for s in pos if s not in selling]) - len(buying)
    ranked = sorted(result["scores"].items(), key=lambda z: -z[1])
    rank = {s: i + 1 for i, (s, _) in enumerate(ranked)}
    bought, skipped, tries = [], [], 0
    for sym, sc in ranked:
        if tries >= VERONICA_BUYS or places <= 0:
            break
        if sym in pos or sym in buying:
            continue                                    # already held: the next best takes the place
        tries += 1
        if not closes.get(sym) or closes[sym] * (1 + COST_PCT) > amount:
            skipped.append(sym)                         # one share costs more than a whole place
            continue
        book.add_order(sym, "BUY", amount=amount, source="bot", rule="M5",
                       note=f"Model rank {rank[sym]} of {result['count']} on {day}: expected to beat the average stock by {100 * sc:+.1f}% over 5 sessions")
        bought.append(sym)
        places -= 1
    st.update(day=day, at=stamp(), scored=result["count"], models=result["models"], amount=amount, sold=sold, bought=bought, skipped=skipped,
              top=[{"symbol": s, "rank": i + 1, "score": round(100 * sc, 2), "held": s in pos, "bought": s in bought,
                    **{k: round(100 * z, 1) for k, z in result["facts"][s].items() if k != "turn"}, "turnover_cr": round(result["facts"][s]["turn"] / 1e7)}
                   for i, (s, sc) in enumerate(ranked[:15])])
    log(f"Veronica {day}: {result['count']} scored, sell {sold or 'none'}, buy {bought or 'none'}" + (f", too dear {skipped}" if skipped else ""))
    return {"sold": sold, "bought": bought}


def run(book, day: str, have: dict, bench_bars: list, fetch_bars, log=print, notes=None) -> dict:
    """The whole end-of-day step. `have`: finished candles the engine already downloaded, {symbol: bars};
    fetch_bars(symbols) gets the rest. Returns {"bought": [...], "bars": {symbol: bars}}."""
    notes = notes if notes is not None else []
    if ((book.a.get("state") or {}).get("day") or "") >= day:
        return {}
    sell_due(book, day)
    box = refresh_list(day, log=log)
    syms = sorted(set(box.get("stocks") or {}) | set(book.a["positions"]))
    if len(syms) < 200:
        raise RuntimeError(f"the stock list has only {len(syms)} stocks")
    bars = {s: have[s] for s in syms if have.get(s)}
    more = fetch_bars([s for s in syms if s not in bars])
    bars.update(more)
    bars = {s: [x for x in b if x[0] <= day] for s, b in bars.items()}
    recent = [s for s, b in bars.items() if b and b[-1][0] >= bench_bars[-min(4, len(bench_bars))][0]]
    bars = {s: b for s, b in bars.items() if len(b) > 60 and b[-1][0] == day}
    if len(bars) < 0.9 * len(recent):                   # Yahoo is sometimes a day behind for many stocks, which would skew the ranking
        raise RuntimeError(f"prices of {day} are missing for {len(recent) - len(bars)} of {len(recent)} stocks; no new buys today")
    try:
        meetings = results_days(day)
    except Exception as e:                              # noqa: BLE001
        meetings = {}
        notes.append(f"Veronica could not read results dates from NSE ({str(e)[:80]}); scored without them.")
    result = score(bars, [b for b in bench_bars if b[0] <= day], meetings)
    if result["day"] != day or result["count"] < 150:
        raise RuntimeError(f"only {result['count']} stocks could be scored for {result['day']}")
    did = trade(book, result, {s: b[-1][4] for s, b in bars.items()}, log)
    did["bars"] = {s: bars[s] for s in did.get("bought", [])}
    return did
