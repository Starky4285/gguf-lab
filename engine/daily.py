"""Daily assessment: after each close, one plain-language report on every bot (docs/data/daily.json).

For each bot: the day's profit, the return since it started against NIFTY over the same days, what it
bought and sold, what is queued for the next session, its record so far (win rate, profit factor, deepest
fall) and a short list of points worth knowing: a losing streak, a holding close to its stop, too few
trades to judge. The app shows the newest day first and keeps DAILY_KEEP days.
"""
from .config import DATA
from .correct import FILE as CORRECTIONS
from .util import load, r2, save, stamp

FILE = DATA / "daily.json"
DAILY_KEEP = 90
ORDER = ("bot", "every", "friday", "vision", "karen", "veronica", "mark7")


def _money(x):
    return f"{'-' if x < 0 else ''}Rs {abs(x):,.0f}"


def _pct(x, d=2):
    return f"{x:+.{d}f}%"


def _base(a, row):
    """The money a return is measured on: start capital, or for Ultron the most it has had in shares."""
    return (row.get("capital_used") or 0.0) if a.get("unlimited") else a["start_capital"]


def _profit(a, row):
    return row["value"] - _base(a, row)


def _stats(a):
    sells = [t for t in a["trades"] if t["side"] == "SELL" and not t.get("resize")]
    wins = [t for t in sells if (t.get("pnl") or 0) > 0]
    losses = [t for t in sells if (t.get("pnl") or 0) <= 0]
    gw, gl = sum(t["pnl"] for t in wins), -sum(t["pnl"] for t in losses)
    streak = 0
    for t in reversed(sells):
        if (t.get("pnl") or 0) > 0:
            break
        streak += 1
    peak, drop = None, 0.0
    for e in a.get("equity") or []:
        b = _base(a, e)
        v = (e["value"] / b) if a.get("unlimited") and b else e["value"]
        peak = v if peak is None else max(peak, v)
        drop = max(drop, 100 * (1 - v / peak)) if peak else drop
    return {"closed": len(sells), "wins": len(wins), "win_pct": round(100 * len(wins) / len(sells)) if sells else None,
            "avg_win_pct": r2(sum(t["pnl_pct"] for t in wins) / len(wins)) if wins else None,
            "avg_loss_pct": r2(sum(t["pnl_pct"] for t in losses) / len(losses)) if losses else None,
            "profit_factor": r2(gw / gl) if gl > 0 else None, "realised": r2(gw - gl),
            "loss_streak": streak, "max_drop_pct": r2(drop)}


def bot_report(book, day, bench_bars):
    a = book.a
    eq = [e for e in a.get("equity") or [] if e["date"] <= day]
    name = a["name"]
    out = {"key": book.key, "name": name, "started": bool(eq), "points": [], "trades": [], "queued": []}
    for o in a["orders"]:
        if o["status"] == "open":
            out["queued"].append({"symbol": o["symbol"], "side": o["side"], "note": o.get("note"), **({"resize": True} if o.get("resize") else {})})
    if not eq or eq[-1]["date"] != day:
        out["points"].append(f"{name} has not started trading yet." if not eq else f"No figures for {day}.")
        return out
    row, prev = eq[-1], (eq[-2] if len(eq) > 1 else None)
    base = _base(a, row)
    profit = _profit(a, row)
    day_pnl = profit - (_profit(a, prev) if prev else 0.0)
    total_pct = 100 * profit / base if base else 0.0
    day_pct = 100 * day_pnl / base if base else 0.0
    # NIFTY over the same days: from the close before the bot's first day
    closes = {b[0]: b[4] for b in bench_bars}
    days = sorted(closes)
    first = eq[0]["date"]
    before = [d for d in days if d < first]
    if not (eq[0].get("invested") or 0) or not before:      # the first row is a day without holdings:
        b0 = closes.get(first) or eq[0].get("bench")        # NIFTY counts from that day's close
    else:                                                   # it traded on its first day: from the close before
        b0, first = closes[before[-1]], before[-1]
    b1 = closes.get(day) or row.get("bench")
    nifty_pct = 100 * (b1 / b0 - 1) if b0 and b1 else None
    pos = a["positions"]
    todays = [t for t in a["trades"] if t["time"][:10] == day]
    for t in todays:
        out["trades"].append({"time": t["time"], "symbol": t["symbol"], "side": t["side"], "qty": t["qty"], "price": t["price"],
                              "pnl": t.get("pnl"), "pnl_pct": t.get("pnl_pct"), "reason": t.get("reason"), "rule": t.get("rule"), **({"resize": True} if t.get("resize") else {})})
    st = _stats(a)
    movers = sorted(((p.get("pnl_pct") or 0, s) for s, p in pos.items()), reverse=True)
    out.update({"value": r2(row["value"]), "base": r2(base), "profit": r2(profit), "total_pct": r2(total_pct),
                "day_pnl": r2(day_pnl), "day_pct": r2(day_pct), "nifty_pct": r2(nifty_pct),
                "vs_nifty": r2(total_pct - nifty_pct) if nifty_pct is not None else None, "since": first,
                "sessions": len(eq), "holdings": len(pos), "invested": r2(row.get("invested") or 0.0),
                "cash": None if a.get("unlimited") else r2(row["cash"]), "stats": st,
                "best": {"symbol": movers[0][1], "pct": r2(movers[0][0])} if movers else None,
                "worst": {"symbol": movers[-1][1], "pct": r2(movers[-1][0])} if len(movers) > 1 else None})

    P = out["points"]
    if nifty_pct is not None and a["trades"]:
        gap = total_pct - nifty_pct
        P.append(f"{'Ahead of' if gap >= 0 else 'Behind'} NIFTY by {abs(gap):.1f} points since {first}: "
                 f"{name} {_pct(total_pct)}, NIFTY {_pct(nifty_pct)}.")
    buys = [t for t in todays if t["side"] == "BUY" and not t.get("resize")]
    sells = [t for t in todays if t["side"] == "SELL" and not t.get("resize")]
    resized = [t["symbol"] for t in todays if t.get("resize")]
    if resized:
        P.append("Resized " + ", ".join(resized) + ".")
    if buys:
        P.append("Bought " + ", ".join(t["symbol"] for t in buys) + ".")
    for t in sells:
        P.append(f"Sold {t['symbol']} for a {'profit' if (t.get('pnl') or 0) > 0 else 'loss'} of {_money(abs(t.get('pnl') or 0))} "
                 f"({_pct(t.get('pnl_pct') or 0, 1)}){': ' + t['reason'].rstrip('.') if t.get('reason') else ''}.")
    if not todays:
        j = next((x for x in reversed(a.get("journal") or []) if x["date"] == day), None)
        P.append(f"No trade: {j['text']}" if j and book.key == "friday" else "No trades today.")
    for e in reversed(load(CORRECTIONS, {}).get("log") or []):
        if e["date"] == day and e["account"] == book.key:
            P.append("Self-correction: " + e["text"])
    if st["loss_streak"] >= 3:
        P.append(f"Warning: the last {st['loss_streak']} closed trades all lost money.")
    if st["max_drop_pct"] >= 5:
        P.append(f"Deepest fall from a high so far: {st['max_drop_pct']:.1f}%.")
    for s, p in pos.items():
        ltp, stop = p.get("ltp"), p.get("stop")
        if ltp and stop and ltp > stop and (ltp / stop - 1) < 0.015:
            P.append(f"{s} is only {100 * (ltp / stop - 1):.1f}% above its stop-loss (Rs {stop:,.2f}).")
    if st["closed"] and st["closed"] < 10:
        P.append(f"Only {st['closed']} closed trade(s) so far ({st['wins']} won): too few to judge the strategy.")
    elif st["closed"] >= 10:
        pf = st["profit_factor"]
        P.append(f"Record: {st['wins']} of {st['closed']} closed trades won ({st['win_pct']}%)"
                 + (f", profit factor {pf:.2f} ({'winners outweigh losers' if pf >= 1 else 'losers outweigh winners'})." if pf else "."))
    q = out["queued"]
    if q:
        P.append("Next session: " + ", ".join(f"{'resize' if x.get('resize') else 'buy' if x['side'] == 'BUY' else 'sell'} {x['symbol']}" for x in q) + ".")
    out["verdict"] = "idle" if not a["trades"] else ("ahead" if (out["vs_nifty"] or 0) >= 0 else "behind") if nifty_pct is not None else "new"
    return out


def build(books, day, bench_bars, market_note=None):
    """Write the report for session `day`. `books` are the accounts after the end-of-day run."""
    bots = sorted((bot_report(b, day, bench_bars) for b in books if b.key != "mine"),
                  key=lambda x: ORDER.index(x["key"]) if x["key"] in ORDER else 99)
    closes = [b for b in bench_bars if b[0] <= day]
    nifty = {"close": closes[-1][4], "day_pct": r2(100 * (closes[-1][4] / closes[-2][4] - 1)) if len(closes) > 1 else None} if closes else {}
    live = [b for b in bots if b.get("day_pct") is not None and b["started"]]
    head = []
    if nifty.get("day_pct") is not None:
        head.append(f"NIFTY {_pct(nifty['day_pct'])} today.")
    if live:
        best = max(live, key=lambda b: b["day_pct"])
        lead = max(live, key=lambda b: b["total_pct"])
        head.append(f"Best today: {best['name']} ({_pct(best['day_pct'])}).")
        head.append(f"Leader so far: {lead['name']} ({_pct(lead['total_pct'])}).")
        traded = [b for b in live if b.get("verdict") in ("ahead", "behind")]
        beat = [b["name"] for b in traded if b["verdict"] == "ahead"]
        head.append(f"{len(beat)} of {len(traded)} bots that have traded are ahead of NIFTY" + (": " + ", ".join(beat) + "." if beat else "."))
    if market_note:
        head.append(market_note)
    old = [d for d in load(FILE, {}).get("days", []) if d.get("date") != day]
    days = sorted(old + [{"date": day, "generated": stamp(), "nifty": nifty, "headline": " ".join(head), "bots": bots}],
                  key=lambda d: d["date"], reverse=True)[:DAILY_KEEP]
    save(FILE, {"updated": stamp(), "days": days})
    return days[0]
