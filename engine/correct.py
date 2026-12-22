"""Self-correction: what a bot changes by itself when it keeps losing (docs/data/corrections.json).

After each close, `step` looks at one bot. When its last CORRECT_STREAK closed trades all lost, or its account is
CORRECT_DROP below its high, two things happen without asking anyone:
  1  Brake: new buys are made at half size until two trades win, or CORRECT_WAIT sessions have passed.
  2  Fix: one rule change is picked from MENU, a short fixed list. It must match what the bot's own losing trades
     have in common (at least CORRECT_MATCH of them), and in a replay of the last year of candles for every stock on
     the list it must beat the current rules, over the whole year and in each half of it. If nothing passes, only
     the brake is used.
Every CORRECT_WAIT sessions a fix is judged: the days since it was made are replayed with and without it, and if
the bot would have done better without it, it is undone and not tried again for CORRECT_BAN sessions.

A bot can never invent a rule: only MENU changes, at most CORRECT_MAX_FIXES at a time, for new buys only. Vision,
Karen and Friday cannot be replayed on the engine's daily candles, so they only get changes that cut risk.
Every step is written to the log the app shows. SELF_CORRECT = False in engine/config.py turns all of this off.
"""
from .config import (CORRECT_BAN, CORRECT_DROP, CORRECT_EDGE, CORRECT_MATCH, CORRECT_MAX_FIXES, CORRECT_MIN_TRADES,
                     CORRECT_SIZE, CORRECT_STREAK, CORRECT_WAIT, CORRECT_WINDOW, COST_PCT, MAX_HOLD_DAYS,
                     MIN_HOLD_FOR_EMA_EXIT, STOP_ATR_MULT)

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
    for o in opts:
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
        if opt in have or st["banned"].get(opt, 0) > st["session"] or (opt.startswith("no") and skipping >= 1):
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


def step(st, days, closed, value, replay=None, drop=CORRECT_DROP, fixes=True):
    """One bot after one close. days: sessions up to today; closed: its closed trades, oldest first, each with out, ret,
    rule, rsi, ext, why; value: its account value. Changes `st` and returns the events of the day."""
    day, ev = days[-1], []
    st["session"] += 1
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
    if streak or fall >= drop:
        losers = [t for t in closed if t["ret"] <= 0][-10:]
        opt, proof = pick_fix(st, losers, days, replay) if fixes else (None, None)
        if opt:
            st["fixes"].append({"opt": opt, "day": day, "checked": now})
        st.update(size=CORRECT_SIZE, braked=now, since=day, high=value)
        ev.append({"type": "correct", "streak": len(last) if streak else None, "fall": 100 * fall, "opt": opt, "proof": proof})
    return ev
