"""Review: what went wrong, why, and what to improve (docs/data/review.json).

After each close the engine looks back at every closed trade and writes a short post-mortem:
  - how the buy looked (RSI, volume, how far above its 20-day EMA, a gap at the open)
  - what happened while it was held (best and worst point, what NIFTY did meanwhile)
  - what happened after the sale, for up to REVIEW_AFTER sessions (did a stopped-out stock recover?)
  - a plain verdict made of tags such as "bought overheated", "never worked", "stop too tight"

From those it builds a review of each bot for the day, the week, the month and the whole trial:
what went well, what went wrong, and what to improve. A suggestion is only made when a pattern has
shown up at least MIN_PATTERN times; with fewer trades it says so instead of guessing. The review only
reads the accounts and never changes a rule or a trade. The changes a losing bot makes itself are in engine/correct.py.
"""
import datetime as dt

from .config import DATA
from .daily import _base, _profit
from .indicators import ema, rsi
from .util import load, r2, save, stamp

FILE = DATA / "review.json"
REVIEW_AFTER = 10                         # sessions a sold stock is followed
MIN_PATTERN = 3                           # a pattern needs this many trades before it becomes a suggestion
KEEP = {"day": 30, "week": 26, "month": 24}
BOTS = ("bot", "every", "friday", "vision", "karen", "veronica", "mark7")
TRADES_KEPT = 300                         # post-mortems kept per bot (Veronica alone closes about 25 trades a week)

TAGS = {
    "market": "The market fell while it was held",
    "overheated": "Bought overheated (RSI 70 or more)",
    "extended": "Bought far above its 20-day average",
    "gap": "Bought after a gap up at the open",
    "never": "Never worked: fell from the start",
    "gaveback": "Was in profit, then gave it all back",
    "fast": "Stopped out within 2 sessions",
    "tight": "Stop too tight: the stock recovered after the sale",
    "rebound": "Rose after the losing sale",
    "saved": "The exit was right: the stock kept falling",
    "early": "Sold too early: the stock kept rising",
    "good_exit": "Good exit: the stock fell after the sale",
    "runner": "A big winner (10% or more)",
}
ADVICE = {
    "overheated": "Losers were often bought with RSI at 70 or more. Test a lower RSI cap for new buys.",
    "extended": "Losers were often bought far above the 20-day EMA. Test skipping buys more than 8% above it.",
    "gap": "Losers often opened with a gap up. Test skipping a buy when the open is 2% or more above the signal close.",
    "never": "Several buys fell from the first day. The entry signals need a stricter test (volume, trend or market filter).",
    "gaveback": "Several trades gave back a good gain. Test moving the stop to the buy price once a trade is well in profit.",
    "fast": "Several trades were stopped out within 2 sessions. Test a wider stop or a smaller position.",
    "tight": "Stopped-out stocks often recovered afterwards. Test a wider stop (for example 2.5 or 3 x ATR).",
    "rebound": "Stocks sold at a loss often rose afterwards. Read the reasons on those trades: if most were quick shake-outs "
               "or market dips, test a wider stop or waiting for a close below the stop before selling.",
    "early": "Winners often kept rising after the sale. Test a longer holding limit or a slower exit than the 20-day EMA.",
    "market": "Most losses came while NIFTY was falling. The market filter matters: test a stricter one.",
}


def _find(dates, day):
    """Index of `day` in the sorted list `dates`, or None."""
    lo, hi = 0, len(dates) - 1
    while lo <= hi:
        mid = (lo + hi) // 2
        if dates[mid] == day:
            return mid
        if dates[mid] < day:
            lo = mid + 1
        else:
            hi = mid - 1
    return None


def trade_review(key, sell, buy, bars, bench):
    """Post-mortem of one closed trade. `bars`: the stock's finished daily candles; `bench`: NIFTY's."""
    entry, exit_ = buy["price"], sell["price"]
    d_in, d_out = buy["time"][:10], sell["time"][:10]
    out = {"id": f"{key}:{sell.get('order') or sell['time']}", "account": key, "symbol": sell["symbol"], "rule": sell.get("rule"),
           "in": d_in, "out": d_out, "entry": entry, "exit": exit_, "qty": sell["qty"], "pnl": sell.get("pnl"),
           "pnl_pct": sell.get("pnl_pct"), "held": sell.get("held_days"), "reason": sell.get("reason"),
           "tags": [], "final": False}
    won = (sell.get("pnl") or 0) > 0
    intraday = d_in == d_out and key == "friday"
    dates = [b[0] for b in bars or []]
    e, x = _find(dates, d_in), _find(dates, d_out)
    tags = []
    if e is not None and x is not None and e >= 1:
        c = [b[4] for b in bars]
        s = e - 1                                           # the signal day
        if s >= 20:
            rs, e20 = rsi(c[:s + 1])[-1], ema(c[:s + 1], 20)[-1]
            vavg = sum(b[5] for b in bars[s - 20:s]) / 20
            out["at_buy"] = {"rsi": r2(rs), "above_ema20_pct": r2(100 * (c[s] / e20 - 1)) if e20 else None,
                             "vol_x": r2(bars[s][5] / vavg) if vavg else None, "gap_pct": r2(100 * (entry / c[s] - 1))}
            if not intraday:
                if rs is not None and rs >= 70:
                    tags.append("overheated")
                if e20 and c[s] / e20 - 1 >= 0.08:
                    tags.append("extended")
                if entry / c[s] - 1 >= 0.02:
                    tags.append("gap")
        if not intraday:
            hi = max(b[2] for b in bars[e:x + 1])
            lo = min(b[3] for b in bars[e:x + 1])
            out["best_pct"], out["worst_pct"] = r2(100 * (hi / entry - 1)), r2(100 * (lo / entry - 1))
            bd = [b[0] for b in bench]
            b0, b1 = _find(bd, dates[s]), _find(bd, d_out)
            if b0 is not None and b1 is not None:
                out["nifty_pct"] = r2(100 * (bench[b1][4] / bench[b0][4] - 1))
            if not won:
                if (out.get("nifty_pct") or 0) <= -1.5:
                    tags.append("market")
                if hi / entry - 1 < 0.01:
                    tags.append("never")
                elif hi / entry - 1 >= 0.03:
                    tags.append("gaveback")
                if x - e <= 2 and "stop" in (sell.get("reason") or "").lower():
                    tags.append("fast")
            elif (sell.get("pnl_pct") or 0) >= 10:
                tags.append("runner")
        after = bars[x + 1:x + 1 + REVIEW_AFTER]
        if after:
            ah, al, ac = max(b[2] for b in after), min(b[3] for b in after), after[-1][4]
            out["after"] = {"sessions": len(after), "now_pct": r2(100 * (ac / exit_ - 1)),
                            "high_pct": r2(100 * (ah / exit_ - 1)), "low_pct": r2(100 * (al / exit_ - 1))}
            if not won and (ah / exit_ - 1 >= 0.03 or ah >= entry):
                tags.append("rebound")
                out["rebound"] = _why_rebound(bars, bench, e, x, entry, exit_, after)
            if not won and ah >= entry and "stop" in (sell.get("reason") or "").lower():
                tags.append("tight")
            elif not won and ac / exit_ - 1 <= -0.03:
                tags.append("saved")
            elif won and ac / exit_ - 1 >= 0.05:
                tags.append("early")
            elif won and ac / exit_ - 1 <= -0.03:
                tags.append("good_exit")
            out["final"] = len(after) >= REVIEW_AFTER
    out["tags"] = tags
    # one plain sentence
    bits = [TAGS[t] for t in tags]
    if not bits:
        bits = ["Worked as planned" if won else "An ordinary loss: no clear mistake in the entry or the exit"]
    extra = []
    if out.get("best_pct") is not None:
        extra.append(f"best point {out['best_pct']:+.1f}%, worst {out['worst_pct']:+.1f}%")
    if out.get("nifty_pct") is not None:
        extra.append(f"NIFTY {out['nifty_pct']:+.1f}% meanwhile")
    if out.get("rebound"):
        bits.append("Why it rose: " + " ".join(out["rebound"]))
    if out.get("after"):
        extra.append(f"{out['after']['now_pct']:+.1f}% in the {out['after']['sessions']} session(s) since the sale")
    out["verdict"] = ". ".join(b.rstrip(".") for b in bits) + "." + (" (" + "; ".join(extra) + ")" if extra else "")
    return out


def _why_rebound(bars, bench, e, x, entry, exit_, after):
    """Reasons a stock rose after it was sold at a loss, from the candles (most telling first)."""
    why = []
    c = [b[4] for b in bars]
    day = bars[x]
    peak_i = max(range(len(after)), key=lambda i: after[i][2])
    back = next((i + 1 for i, b in enumerate(after) if b[2] >= entry), None)
    if day[4] >= exit_ * 1.01:
        why.append(f"The dip lasted only part of the day: it closed {100 * (day[4] / exit_ - 1):.1f}% above the sale price the same day.")
    if x >= 1 and day[1] <= c[x - 1] * 0.98 and exit_ <= day[1] * 1.005:
        why.append(f"It was sold into a gap-down open ({100 * (day[1] / c[x - 1] - 1):.1f}%), where prices are often at their worst.")
    if back and back <= 3:
        why.append(f"A quick shake-out: it was back above the buy price within {back} session(s).")
    bd = [b[0] for b in bench]
    b0, b1 = _find(bd, day[0]), _find(bd, after[peak_i][0])
    if b0 is not None and b1 is not None and b1 > b0:
        nf = 100 * (bench[b1][4] / bench[b0][4] - 1)
        if nf >= 1:
            why.append(f"The whole market rose: NIFTY gained {nf:.1f}% over the same sessions.")
        elif nf <= -0.5:
            why.append(f"It rose against the market (NIFTY {nf:+.1f}%), so the strength was the stock's own.")
    e50 = ema(c[:x + 1], 50)[-1] if x >= 50 else None
    if e50 and exit_ > e50:
        why.append("The bigger trend was never broken: the sale price was still above the 50-day EMA.")
    lo = min(b[3] for b in bars[e:x + 1])
    if lo and exit_ <= lo * 1.01:
        why.append("The sale was within 1% of the lowest price of the whole trade.")
    vavg = sum(b[5] for b in bars[max(0, x - 20):x]) / max(1, min(20, x))
    if vavg and day[5] < vavg:
        why.append("The fall came on below-average volume, a sign of weak selling.")
    if not why:
        why.append("No clear reason in the price data; check the news for the days after the sale.")
    return why[:4]


def _pair(a):
    """(sell, buy) pairs of an account's closed trades."""
    last_buy, out = {}, []
    for t in a.get("trades") or []:
        if t.get("resize"):
            continue
        if t["side"] == "BUY":
            last_buy[t["symbol"]] = t
        elif t["symbol"] in last_buy:
            out.append((t, last_buy[t["symbol"]]))
    return out


def _period_ret(a, start, end):
    eq = a.get("equity") or []
    inside = [e for e in eq if start <= e["date"] <= end]
    if not inside:
        return None
    before = [e for e in eq if e["date"] < start]
    base = _base(a, inside[-1])
    gain = _profit(a, inside[-1]) - (_profit(a, before[-1]) if before else 0.0)
    return r2(100 * gain / base) if base else None


def _nifty_ret(bench, start, end):
    inside = [b for b in bench if start <= b[0] <= end]
    before = [b for b in bench if b[0] < start]
    if not inside or not before:
        return None
    return r2(100 * (inside[-1][4] / before[-1][4] - 1))


def bot_period(a, key, trades, start, end, bench, kind):
    t0 = start
    mine = [t for t in trades if t["account"] == key and t0 <= t["out"] <= end]
    wins = [t for t in mine if (t["pnl"] or 0) > 0]
    losses = [t for t in mine if (t["pnl"] or 0) <= 0]
    if kind == "all":                                       # each bot is measured from its own first day
        eq = a.get("equity") or []
        if eq:
            start = eq[0]["date"]
            if not (eq[0].get("invested") or 0):                # a first day without holdings: NIFTY counts from its close
                later = [b[0] for b in bench if b[0] > start]
                start = later[0] if later else start
    ret, nifty = _period_ret(a, start, end), _nifty_ret(bench, start, end)
    out = {"key": key, "name": a["name"], "closed": len(mine), "wins": len(wins), "net": r2(sum(t["pnl"] or 0 for t in mine)),
           "ret_pct": ret, "nifty_pct": nifty, "well": [], "wrong": [], "improve": []}
    well, wrong, imp = out["well"], out["wrong"], out["improve"]
    if ret is not None and nifty is not None and a.get("trades"):
        (well if ret >= nifty else wrong).append(
            f"{a['name']} {ret:+.2f}% against NIFTY {nifty:+.2f}%: {'ahead' if ret >= nifty else 'behind'} by {abs(ret - nifty):.2f} points.")
    for t in sorted(wins, key=lambda t: -(t["pnl"] or 0))[:3]:
        well.append(f"{t['symbol']} {t['pnl_pct']:+.1f}% (Rs {t['pnl']:,.0f}): {t['verdict']}")
    for t in sorted(losses, key=lambda t: t["pnl"] or 0)[:5]:
        wrong.append(f"{t['symbol']} {t['pnl_pct']:+.1f}% (-Rs {abs(t['pnl'] or 0):,.0f}), {t.get('reason') or 'sold'}: {t['verdict']}")
    # holdings deep under water are part of "what went wrong" too
    for sym, p in (a.get("positions") or {}).items():
        if (p.get("pnl_pct") or 0) <= -4:
            wrong.append(f"Still holding {sym} at {p['pnl_pct']:+.1f}%.")
    # patterns -> suggestions
    if kind != "day":
        counts = {}
        for t in losses:
            for tag in t["tags"]:
                counts[tag] = counts.get(tag, 0) + 1
        early = sum(1 for t in wins if "early" in t["tags"])
        if early:
            counts["early"] = early
        for tag, n in sorted(counts.items(), key=lambda x: -x[1]):
            if n >= MIN_PATTERN and tag in ADVICE:
                imp.append(f"{ADVICE[tag]} ({n} of {len(wins) if tag == 'early' else len(losses)} {'winners' if tag == 'early' else 'losers'})")
        by_rule = {}
        for t in mine:
            by_rule.setdefault(t.get("rule") or "?", []).append(t["pnl_pct"] or 0)
        for rule, v in sorted(by_rule.items()):
            if len(v) >= 5 and sum(v) / len(v) < 0:
                imp.append(f"Rule {rule} is losing: {len(v)} trades, average {sum(v) / len(v):+.1f}%, "
                           f"{sum(1 for x in v if x > 0)} won. Test tightening it or giving it lower priority.")
        if len(mine) >= 8 and wins and losses:
            aw = sum(t["pnl_pct"] for t in wins) / len(wins)
            al = -sum(t["pnl_pct"] for t in losses) / len(losses)
            need = 100 * al / (aw + al)
            got = 100 * len(wins) / len(mine)
            if got < need:
                imp.append(f"Winners average {aw:+.1f}% and losers -{al:.1f}%, so it needs to win {need:.0f}% of trades to break even; "
                           f"it won {got:.0f}%. Either the entries or the size of the winners has to improve.")
        if not imp:
            imp.append("No closed trades in this period yet, so there is nothing to learn from so far." if not mine else
                       f"Only {len(mine)} closed trade(s) in this period: too few to see a pattern, so no change is suggested."
                       if len(mine) < 2 * MIN_PATTERN else "No repeated mistake stands out in this period.")
    if not mine and not wrong and not well:
        out["note"] = "No trades yet." if not a.get("trades") else "No closed trades in this period."
    return out


def _periods(day):
    d = dt.date.fromisoformat(day)
    monday = d - dt.timedelta(days=d.weekday())
    month_start = d.replace(day=1)
    iso = d.isocalendar()
    return {"day": (day, day, day, day),
            "week": (f"{iso[0]}-W{iso[1]:02d}", monday.isoformat(), day, f"Week of {monday.isoformat()}"),
            "month": (day[:7], month_start.isoformat(), day, d.strftime("%B %Y"))}


def build(books, day, bars_by_sym, bench):
    """Refresh every open post-mortem and write the day, week, month and whole-trial reviews."""
    old = load(FILE, {})
    done = {t["id"]: t for t in old.get("trades", []) if t.get("final")}
    trades = []
    accounts = {b.key: b.a for b in books if b.key in BOTS}
    for key, a in accounts.items():
        for sell, buy in _pair(a):
            tid = f"{key}:{sell.get('order') or sell['time']}"
            trades.append(done.get(tid) or trade_review(key, sell, buy, bars_by_sym.get(sell["symbol"]) or [], bench))
    trades.sort(key=lambda t: (t["out"], t["id"]), reverse=True)
    seen = {}
    trades = [t for t in trades if seen.setdefault(t["account"], []).append(1) or len(seen[t["account"]]) <= TRADES_KEPT]
    out = {"updated": stamp(), "date": day, "tags": TAGS, "trades": trades,
           "day": old.get("day", []), "week": old.get("week", []), "month": old.get("month", [])}
    for kind, (pid, start, end, label) in _periods(day).items():
        row = {"id": pid, "label": label, "from": start, "to": end, "nifty_pct": _nifty_ret(bench, start, end),
               "bots": [bot_period(a, key, trades, start, end, bench, kind) for key, a in accounts.items()]}
        out[kind] = sorted([p for p in out[kind] if p["id"] != pid] + [row], key=lambda p: p["to"], reverse=True)[:KEEP[kind]]
    first = min((e["date"] for a in accounts.values() for e in a.get("equity") or []), default=day)
    out["all"] = {"id": "all", "label": "Whole trial", "from": first, "to": day, "nifty_pct": _nifty_ret(bench, first, day),
                  "bots": [bot_period(a, key, trades, first, day, bench, "all") for key, a in accounts.items()]}
    save(FILE, out)
    return out
