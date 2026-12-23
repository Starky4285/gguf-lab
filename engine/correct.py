"""Self-correction: what a bot changes by itself when it keeps losing (docs/data/corrections.json).

After each close `step` looks at every bot in MODE. A correction starts when its last CORRECT_STREAK closed trades all
lost, or its account is CORRECT_DROP below its high.

Jarvis and Ultron ("fix"): one rule change is picked from MENU, a short fixed list. It must match what the bot's own
losing trades have in common (at least CORRECT_MATCH of the last 10), and in a replay of the last year of candles for
every stock on the list it must beat the current rules, over the whole year and in each half of it. If nothing passes,
nothing changes. Every CORRECT_WAIT sessions a fix is judged: the days since it was made are replayed with and without
it, and if the bot would have done better without it, it is undone and not tried again for CORRECT_BAN sessions.

Karen and Friday ("brake"): their trades cannot be replayed on daily candles, so they only cut risk: new buys at half
size until two trades win or CORRECT_WAIT sessions have passed. Vision is left alone: over 4 years, cutting it back
after a fall lost more than it saved. The same test (engine/correct_study.py) is why Jarvis and Ultron have no brake.

A bot can never invent a rule: only MENU changes, at most CORRECT_MAX_FIXES at a time, for new buys only. Every step is
written to the log the app shows. SELF_CORRECT = False in engine/config.py turns all of this off.
"""
from .config import (BOT_SKIP_RULES, CORRECT_BAN, CORRECT_DROP, CORRECT_EDGE, CORRECT_MATCH, CORRECT_MAX_FIXES, CORRECT_MIN_TRADES,
                     CORRECT_SIZE, CORRECT_STREAK, CORRECT_WAIT, CORRECT_WINDOW, COST_PCT, DATA, MARKET_FILTER_EMA,
                     MAX_HOLD_DAYS, MIN_HOLD_FOR_EMA_EXIT, SELF_CORRECT, STOP_ATR_MULT)
from .indicators import ema
from .util import load, save, stamp

FILE = DATA / "corrections.json"
MODE = {"bot": "fix", "every": "fix", "karen": "brake", "friday": "brake"}      # Vision: none, see above
LOG_KEEP = 200
# Rule settings a bot has from the start (engine/config.py), written as MENU options. A bot's replays include them,
# and it cannot pick them as a fix.
BASE = {"bot": tuple("no" + r for r in BOT_SKIP_RULES)}

RULE_ORDER = {"R1": 0, "R2": 1, "R3": 2}
# One entry per change a bot may make. "match" tells from a losing trade whether this change would have addressed it.
MENU = {
    "rsi70": {"set": {"rsi_max": 70}, "text": "Skip stocks with RSI at 70 or more",
              "why": "were bought overheated (RSI 70 or more)", "match": lambda t: (t.get("rsi") or 0) >= 70},
    "ext8": {"set": {"ext_max": 8}, "text": "Skip stocks more than 8% above their 20-day EMA",
             "why": "were bought more than 8% above the 20-day EMA", "match": lambda t: (t.get("ext") or 0) >= 8},
    "stop3": {"set": {"stop_atr": 3.0}, "text": "Wider stop-loss: 3 x ATR instead of 2",
              "why": "ended at the stop-loss", "match": lambda t: "stop" in (t.get("why") or "").lower()},
    "noR1": {"set": {"skip": ("R1",)}, "text": "No more buys on R1 (reversal)",
             "why": "were R1 (reversal) buys", "match": lambda t: t.get("rule") == "R1"},
    "noR2": {"set": {"skip": ("R2",)}, "text": "No more buys on R2 (breakout)",
             "why": "were R2 (breakout) buys", "match": lambda t: t.get("rule") == "R2"},
    "noR3": {"set": {"skip": ("R3",)}, "text": "No more buys on R3 (trend)",
             "why": "were R3 (trend) buys", "match": lambda t: t.get("rule") == "R3"},
}


def settings(opts) -> dict:
    """The rule settings with these MENU changes applied."""
    out = {"rsi_max": None, "ext_max": None, "stop_atr": STOP_ATR_MULT, "skip": ()}
    for o in dict.fromkeys(opts):
        for k, v in MENU[o]["set"].items():
            out[k] = tuple(out[k]) + tuple(v) if k == "skip" else v
    return out


def allowed(cfg, rule, rsi, ext) -> bool:
    """May a new buy be made under these settings? ext: % above the 20-day EMA."""
    return not (rule in cfg["skip"] or (cfg["rsi_max"] and rsi is not None and rsi >= cfg["rsi_max"])
                or (cfg["ext_max"] and ext is not None and ext >= cfg["ext_max"]))


# ------------------------------------------------------------------------------------------------
# Replay
# ------------------------------------------------------------------------------------------------
class Replay:
    """Every signal in a set of stocks, traded with any combination of MENU changes (each worked out once)."""

    def __init__(self, series, market_ok, start_day, liquid=None):
        self.series, self.cache, self.sig = series, {}, {}
        for sym, s in series.items():
            first = next((i for i, d in enumerate(s.d) if d >= start_day), len(s.d))
            need = liquid(sym) if liquid else True
            self.sig[sym] = [(i, r) for i in range(max(70, first), len(s.d) - 1)
                             if s.atr[i] and market_ok(s.d[i]) and (not need or s.liquid(i)) for r in [s.rules(i)] if r]

    def trades(self, opts):
        key = frozenset(opts)
        if key not in self.cache:
            cfg = settings(sorted(key))
            self.cache[key] = [t for sym, s in self.series.items() for t in self._stock(s, self.sig[sym], cfg)]
        return self.cache[key]

    @staticmethod
    def _stock(s, signals, cfg):
        out, free, n = [], 0, len(s.d)
        for i, rules in signals:
            if i < free:
                continue
            ext = 100 * (s.c[i] / s.e20[i] - 1) if s.e20[i] else None
            rules = [r for r in rules if allowed(cfg, r, s.rsi[i], ext)]
            if not rules:
                continue
            e = i + 1
            entry, stop = s.o[e], s.o[e] - cfg["stop_atr"] * s.atr[i]
            j, px, why = e, None, None
            while j < n:
                if s.l[j] <= stop:
                    px, why = (s.o[j] if j > e and s.o[j] < stop else stop), "stop"
                    break
                held = j - e
                if j + 1 < n and held >= MAX_HOLD_DAYS:
                    j, px, why = j + 1, s.o[j + 1], "time"
                    break
                if j + 1 < n and held >= MIN_HOLD_FOR_EMA_EXIT and s.e20[j] and s.c[j] < s.e20[j]:
                    j, px, why = j + 1, s.o[j + 1], "ema"
                    break
                j += 1
            if px is None:
                j, px, why = n - 1, s.c[n - 1], "open"
            out.append({"sym": s.sym, "rule": rules[0], "in": s.d[e], "out": s.d[j], "why": why, "rsi": s.rsi[i], "ext": ext,
                        "ret": px * (1 - COST_PCT) / (entry * (1 + COST_PCT)) - 1,
                        "rank": (RULE_ORDER[rules[0]], -(s.volx[i] or 0))})
            free = j + 1
        return out

    def average(self, opts, start, end):
        """(average % a trade, trades) for buys from `start` whose trade had ended by `end`."""
        r = [t["ret"] for t in self.trades(opts) if start <= t["in"] and t["out"] <= end and t["why"] != "open"]
        return (100 * sum(r) / len(r) if r else 0.0), len(r)


# ------------------------------------------------------------------------------------------------
# Decisions (the same code runs live and in engine/correct_study.py)
# ------------------------------------------------------------------------------------------------
def new_state() -> dict:
    return {"size": 1.0, "fixes": [], "banned": {}, "since": "", "high": None, "session": 0, "braked": None}


def pick_fix(st, losers, days, replay):
    """The MENU change that passes the checks by the widest margin: (option, evidence) or (None, None)."""
    have = [f["opt"] for f in st["fixes"]]
    if replay is None or len(have) >= CORRECT_MAX_FIXES:
        return None, None
    window = days[-CORRECT_WINDOW:]
    start, mid, end = window[0], window[len(window) // 2], window[-1]
    base = [replay.average(have, *w) for w in ((start, end), (start, mid), (mid, end))]
    skipping = sum(o.startswith("no") for o in have)
    best = (None, None)
    for opt, m in MENU.items():
        if opt in have or opt in getattr(replay, "base", ()) or st["banned"].get(opt, 0) > st["session"] or (opt.startswith("no") and skipping >= 1):
            continue
        n = sum(1 for t in losers if m["match"](t))
        if n < CORRECT_MATCH:
            continue
        new = [replay.average(have + [opt], *w) for w in ((start, end), (start, mid), (mid, end))]
        gain = new[0][0] - base[0][0]
        if new[0][1] < CORRECT_MIN_TRADES or gain < CORRECT_EDGE or any(a[0] < b[0] for a, b in zip(new[1:], base[1:])):
            continue
        if best[1] is None or gain > best[1]["gain"]:
            best = (opt, {"gain": gain, "new": new[0][0], "old": base[0][0], "trades": new[0][1], "matched": n, "of": len(losers)})
    return best


def step(st, days, closed, value, replay=None, fixes=True, brake=False):
    """One bot after one close. days: sessions up to today; closed: its closed trades, oldest first, each with out, ret,
    rule, rsi, ext, why; value: its account value. Changes `st` and returns the events of the day."""
    day, ev = days[-1], []
    st["session"] += max(1, sum(d > st["last"] for d in days)) if st.get("last") else 1     # a missed run's sessions count too
    now = st["session"]
    st["high"] = value if st["high"] is None else max(st["high"], value)
    recent = [t for t in closed if t["out"] > st["since"]]

    if st["size"] < 1:
        wins = sum(1 for t in recent if t["ret"] > 0)
        if wins >= 2 or now - st["braked"] >= CORRECT_WAIT:
            st["size"], st["braked"] = 1.0, None
            ev.append({"type": "release", "wins": wins})

    for f in list(st["fixes"]):
        if replay is None or now - f["checked"] < CORRECT_WAIT:
            continue
        have = [x["opt"] for x in st["fixes"]]
        new, n1 = replay.average(have, f["day"], day)
        old, n0 = replay.average([o for o in have if o != f["opt"]], f["day"], day)
        if min(n0, n1) < 10:
            continue                                    # too few signals to judge: look again tomorrow
        f["checked"] = now
        if new < old:
            st["fixes"].remove(f)
            st["banned"][f["opt"]] = now + CORRECT_BAN
        ev.append({"type": "undo" if new < old else "keep", "opt": f["opt"], "new": new, "old": old, "trades": n1})

    last = recent[-CORRECT_STREAK:]
    streak = len(last) == CORRECT_STREAK and all(t["ret"] <= 0 for t in last)
    fall = 1 - value / st["high"] if st["high"] else 0.0
    if streak or fall >= CORRECT_DROP:
        losers = [t for t in closed if t["ret"] <= 0][-10:]
        opt, proof = pick_fix(st, losers, days, replay) if fixes else (None, None)
        if opt:
            st["fixes"].append({"opt": opt, "day": day, "checked": now})
        if brake:
            st.update(size=CORRECT_SIZE, braked=now)
        st.update(since=day, high=value)
        ev.append({"type": "correct", "streak": len(last) if streak else None, "fall": 100 * fall, "opt": opt, "proof": proof})
    return ev


# ------------------------------------------------------------------------------------------------
# Live
# ------------------------------------------------------------------------------------------------
class LazyReplay:
    """The replay over the candles of this run, only worked out when a decision needs it."""

    def __init__(self, bars_by_sym, watch, bench_bars):
        self.args, self.replay = (bars_by_sym, watch, bench_bars), None

    def average(self, *a):
        if self.replay is None:
            from .backtest import Series
            bars, watch, bench = self.args
            nifty = Series("NIFTY", bench)
            level = ema(nifty.c, MARKET_FILTER_EMA) if MARKET_FILTER_EMA else None
            ok = {d: level is None or bool(level[i] and nifty.c[i] > level[i]) for i, d in enumerate(nifty.d)}
            series = {s: Series(s, b) for s, b in bars.items() if len(b) >= 100}
            self.replay = Replay(series, lambda d: ok.get(d, False), nifty.d[-CORRECT_WINDOW - 1:][0], lambda s: s not in watch)
        return self.replay.average(*a)


class Based:
    """A replay as one bot sees it: its own starting rules are always on."""

    def __init__(self, replay, base):
        self.replay, self.base = replay, tuple(base)

    def average(self, opts, *window):
        return self.replay.average(list(opts) + list(self.base), *window)


def live(key) -> dict:
    """What the engine must apply to a bot's new buys now: its size (1 or less) and rule settings."""
    st = (load(FILE, {}).get("bots") or {}).get(key) if SELF_CORRECT and key in MODE else None
    st = st or new_state()
    return {"size": st["size"], **settings([f["opt"] for f in st["fixes"] if f["opt"] in MENU] + list(BASE.get(key, ())))}


def _profit(a, row) -> float:
    return row["value"] - ((row.get("capital_used") or 0.0) if a.get("unlimited") else a["start_capital"])


def _closed(key, a, bars_by_sym, bench):
    from .review import _pair, trade_review
    out = []
    for sell, buy in _pair(a):
        ab = trade_review(key, sell, buy, bars_by_sym.get(sell["symbol"]) or [], bench).get("at_buy") or {}
        out.append({"sym": sell["symbol"], "out": sell["time"][:10], "ret": sell.get("pnl") or 0.0, "rule": sell.get("rule"),
                    "rsi": ab.get("rsi"), "ext": ab.get("above_ema20_pct"), "why": sell.get("reason")})
    return out


def _streak(st, closed) -> int:
    n = 0
    for t in reversed([t for t in closed if t["out"] > st["since"]]):
        if t["ret"] > 0:
            break
        n += 1
    return n


def _tell(name, e, mode) -> str:
    """One event in plain words."""
    if e["type"] == "release":
        return f"{name} is back to full-size buys" + (" after two winning trades." if e["wins"] >= 2 else f": {CORRECT_WAIT} sessions have passed.")
    if e["type"] in ("undo", "keep"):
        text = MENU[e["opt"]]["text"]
        nums = f"{e['new']:+.2f}% a trade with it, {e['old']:+.2f}% without it, over {e['trades']} trades replayed since it was made"
        return f"{name} undid its change \"{text}\": {nums}." if e["type"] == "undo" else f"{name} keeps its change \"{text}\": {nums}."
    cause = (f"{name} lost {e['streak']} trades in a row" if e["streak"] else f"{name} fell {e['fall']:.1f}% from its high")
    if mode == "brake":
        return f"{cause}. New buys are at half size until two trades win, or for {CORRECT_WAIT} sessions."
    if not e["opt"]:
        return f"{cause}. No change from its list passed the check on past prices, so its rules stay as they are."
    m, p = MENU[e["opt"]], e["proof"]
    return (f"{cause}. It changed a rule: {m['text']}. {p['matched']} of its last {p['of']} losing trades {m['why']}. Over the last year the change "
            f"gave {p['new']:+.2f}% a trade against {p['old']:+.2f}% without it ({p['trades']} trades).")


def _status(st, mode, streak, value) -> str:
    fall = 100 * (1 - value / st["high"]) if st["high"] else 0.0
    now = [MENU[f["opt"]]["text"] + f" (since {f['day']})" for f in st["fixes"]]
    if st["size"] < 1:
        now.append("New buys at half size")
    return ("; ".join(now) if now else "Normal rules") + f". Losses in a row: {streak}. Below its high: {max(fall, 0):.1f}%."


def run(books, days, bars_by_sym, watch, bench, act=True) -> list:
    """Check these bots after the close of days[-1], once a session. Saves the state and returns the new log entries."""
    if not SELF_CORRECT or not days:
        return []
    data = load(FILE, {})
    bots, log, new = data.setdefault("bots", {}), data.setdefault("log", []), []
    replay = LazyReplay(bars_by_sym, watch, bench)
    for book in books:
        key, a = book.key, book.a
        mode = MODE.get(key)
        if not mode:
            continue
        st = bots.get(key)
        # The account as a multiple of the money its return is measured on. Ultron's money grows as it buys, so its
        # high is converted to today's money: the same profit on more money is not a fall.
        base = (a.get("capital_used") if a.get("unlimited") else a["start_capital"]) or 1.0
        if st is None:
            st = bots[key] = {**new_state(), "high": 1 + max([_profit(a, r) for r in a.get("equity") or []] or [0.0]) / base, "base": base}
        if st.get("last", "") >= days[-1]:
            continue
        st["high"], st["base"] = 1 + (st["high"] - 1) * st["base"] / base, base
        value, closed = 1 + _profit(a, a) / base, _closed(key, a, bars_by_sym, bench)
        if act:
            for e in step(st, days, closed, value, Based(replay, BASE.get(key, ())) if mode == "fix" else None, fixes=mode == "fix", brake=mode == "brake"):
                new.append({"date": days[-1], "at": stamp(), "account": key, "type": e["type"], "opt": e.get("opt"), "text": _tell(a["name"], e, mode)})
            st["last"] = days[-1]
        st.update(mode=mode, name=a["name"], status=_status(st, mode, _streak(st, closed), value))
    data["log"] = (new + log)[:LOG_KEEP]
    data["updated"] = stamp()
    save(FILE, data)
    return new
