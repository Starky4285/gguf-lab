"""Dummy trading accounts: cash, positions, orders, trades and a daily equity curve."""
import datetime as dt
import math
import uuid

from .config import ACCOUNTS, COST_PCT, FRIDAY_COST_PCT, START_CAPITAL
from .util import load, now, parse, r2, save, session_open, stamp, today

NAMES = {"bot": "Jarvis", "mine": "My trades", "every": "Ultron", "friday": "Friday", "vision": "Vision", "karen": "Karen", "veronica": "Veronica", "mark7": "Mark 7"}
# Jarvis: limited cash; Ultron: unlimited; Friday: one compounding trade a day (engine/friday.py)
UNLIMITED = {"every"}                     # accounts with no cash limit: they borrow what they need
COSTS = {"friday": FRIDAY_COST_PCT}       # per-side charges; every other account pays COST_PCT (delivery)


def new_account(key: str) -> dict:
    a = {"key": key, "name": NAMES.get(key, key), "start_capital": START_CAPITAL, "cash": START_CAPITAL,
         "created": stamp(), "positions": {}, "orders": [], "trades": [], "equity": [], "updated": stamp()}
    if key in UNLIMITED:
        # Starts with nothing; cash goes below zero as it buys. capital_used is the most money it ever
        # had tied up, and its return is profit divided by that.
        a.update(start_capital=0.0, cash=0.0, unlimited=True, capital_used=0.0)
    return a


class Book:
    def __init__(self, key: str):
        self.key = key
        self.path = ACCOUNTS / f"{key}.json"
        self.a = load(self.path, None) or new_account(key)
        self.a["name"] = NAMES.get(key, self.a.get("name", key))
        self.cost = COSTS.get(key, COST_PCT)
        self.a["cost_pct"] = self.cost

    # -- persistence ---------------------------------------------------------------------------
    def save(self, quotes: dict = None) -> None:
        self.a["updated"] = stamp()
        if quotes is not None:
            self.mark(quotes)
        save(self.path, self.a)

    # -- orders -----------------------------------------------------------------------------------
    def find(self, oid):
        return next((o for o in self.a["orders"] if o["id"] == oid), None)

    def open_orders(self):
        return [o for o in self.a["orders"] if o["status"] == "open"]

    def add_order(self, symbol, side, qty=None, amount=None, otype="MARKET", limit=None, stop=None,
                  source="app", oid=None, created=None, note=None, rule=None, stop_atr=None) -> dict:
        o = {"id": oid or uuid.uuid4().hex[:10], "created": created or stamp(), "symbol": symbol,
             "side": side, "qty": qty, "amount": amount, "type": otype, "limit": limit, "stop": stop,
             "status": "open", "source": source, "rule": rule, "stop_atr": stop_atr, "note": note,
             "fill_price": None, "fill_time": None, "reason": None}
        if self.find(o["id"]):
            return self.find(o["id"])
        self.a["orders"].append(o)
        return o

    def cancel(self, oid, reason="Cancelled by you") -> bool:
        o = self.find(oid)
        if o and o["status"] == "open":
            o["status"], o["reason"] = "cancelled", reason
            return True
        return False

    def reject(self, o, reason):
        o["status"], o["reason"] = "rejected", reason

    def fill(self, o, price: float, when: dt.datetime) -> bool:
        """Execute an order at `price`. Returns True if filled."""
        sym, price = o["symbol"], float(price)
        if price <= 0:
            self.reject(o, "No valid price")
            return False
        if o["side"] == "BUY":
            qty = o["qty"] or math.floor((o["amount"] or 0) / price)
            if o.get("fit"):                            # Mark 7: no more than the cash allows
                qty = min(qty, math.floor(self.a["cash"] / (1 + self.cost) / price))
            if qty < 1:
                self.reject(o, "Amount too small for one share")
                return False
            value = qty * price
            charges = value * self.cost
            if not self.a.get("unlimited") and value + charges > self.a["cash"] + 1e-6:
                self.reject(o, f"Not enough cash (need Rs {value + charges:,.0f}, have Rs {self.a['cash']:,.0f})")
                return False
            pos = self.a["positions"].get(sym)
            if pos:
                total = pos["qty"] + qty
                pos["avg"] = round((pos["avg"] * pos["qty"] + value + charges) / total, 4)
                pos["qty"] = total
            else:
                pos = {"qty": qty, "avg": round((value + charges) / qty, 4), "opened": stamp(when), "days": 0,
                       "rule": o.get("rule"), "stop": None}
                self.a["positions"][sym] = pos
            if o.get("stop"):
                pos["stop"] = float(o["stop"])
            elif o.get("stop_atr"):
                pos["stop"] = r2(price - o["stop_atr"])
            self.a["cash"] -= value + charges
            if self.a.get("unlimited"):
                self.a["capital_used"] = r2(max(self.a.get("capital_used") or 0.0, -self.a["cash"]))
            self.a["trades"].append({"time": stamp(when), "symbol": sym, "side": "BUY", "qty": qty,
                                     "price": r2(price), "value": r2(value), "charges": r2(charges),
                                     "pnl": None, "rule": o.get("rule"), "order": o["id"]})
        else:
            pos = self.a["positions"].get(sym)
            if not pos:
                self.reject(o, "You don't hold this stock")
                return False
            qty = o["qty"] or pos["qty"]
            if qty > pos["qty"]:
                self.reject(o, f"You hold only {pos['qty']} shares")
                return False
            value = qty * price
            charges = value * self.cost
            pnl = value - charges - pos["avg"] * qty
            self.a["cash"] += value - charges
            self.a["trades"].append({"time": stamp(when), "symbol": sym, "side": "SELL", "qty": qty,
                                     "price": r2(price), "value": r2(value), "charges": r2(charges),
                                     "pnl": r2(pnl), "pnl_pct": r2(100 * pnl / (pos["avg"] * qty)),
                                     "rule": pos.get("rule"), "held_days": pos.get("days"),
                                     "reason": o.get("note"), "order": o["id"]})
            pos["qty"] -= qty
            if pos["qty"] <= 0:
                del self.a["positions"][sym]
        if o.get("resize"):                             # a monthly change of size, not a trade that was opened or closed
            self.a["trades"][-1]["resize"] = True
        o["status"], o["fill_price"], o["fill_time"], o["qty"] = "filled", r2(price), stamp(when), qty
        return True

    # -- valuation --------------------------------------------------------------------------------
    def mark(self, quotes: dict) -> None:
        invested = 0.0
        for sym, pos in self.a["positions"].items():
            q = quotes.get(sym)
            ltp = q["ltp"] if q else pos.get("ltp") or pos["avg"]
            pos["ltp"] = r2(ltp)
            pos["value"] = r2(ltp * pos["qty"])
            pos["pnl"] = r2((ltp - pos["avg"]) * pos["qty"])
            pos["pnl_pct"] = r2(100 * (ltp / pos["avg"] - 1))
            pos["day_change_pct"] = q.get("pct") if q else None
            invested += ltp * pos["qty"]
        self.a["cash"] = round(self.a["cash"], 2)
        self.a["invested"] = r2(invested)
        if self.a.get("unlimited"):
            used = self.a.get("capital_used") or 0.0
            pnl = self.a["cash"] + invested                 # it started with nothing
            self.a["value"] = r2(used + pnl)                # money put in plus profit
            self.a["pnl"] = r2(pnl)
            self.a["pnl_pct"] = r2(100 * pnl / used) if used else 0.0
            return
        self.a["value"] = r2(self.a["cash"] + invested)
        self.a["pnl"] = r2(self.a["value"] - self.a["start_capital"])
        self.a["pnl_pct"] = r2(100 * (self.a["value"] / self.a["start_capital"] - 1))

    def snapshot(self, day: str, bench_close) -> None:
        row = {"date": day, "value": self.a.get("value", self.a["cash"]), "cash": self.a["cash"],
               "invested": self.a.get("invested", 0.0), "bench": bench_close}
        if self.a.get("unlimited"):
            row["capital_used"] = self.a.get("capital_used") or 0.0
        eq = self.a["equity"]
        if eq and eq[-1]["date"] == day:
            eq[-1] = row
        else:
            eq.append(row)

    def held_symbols(self):
        return set(self.a["positions"])


def due_at_open(order: dict, day: dt.date) -> bool:
    """An order placed before `day`'s 09:15 is executed at that session's opening price."""
    return parse(order["created"]) < session_open(day)
