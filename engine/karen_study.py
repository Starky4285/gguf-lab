"""Did outside calls help in the past? An event study for Karen's rules (run by .github/workflows/karen-study.yml).

For every insider trade (NSE's old disclosure list, January 2025 to April 2026) and every fund deal (January 2025
to now) in today's stock list: buy at the first open after it was published, and compare the return after 5 to 60
sessions with the average stock of the same list over the same days (this cancels most of the survivorship bias that
comes from using today's list) and with NIFTY. Broker calls cannot be tested: old headlines are not available.
"""
import datetime as dt
import json
import statistics as st
import sys
from concurrent.futures import ThreadPoolExecutor

from . import calls as C
from .config import BENCHMARK, COST_PCT
from .prices import many
from .run import load_watchlist
from .universe import extra_stocks

H = (5, 10, 20, 40, 60)


def months(a, b):
    while a <= b:
        e = min((a.replace(day=28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1), b)
        yield a, e
        a = e + dt.timedelta(days=1)


def main():
    watch = load_watchlist()
    stocks = [s for s in watch + extra_stocks(watch) if s.type == "stock" and s.nse_symbol]
    sym = {s.nse_symbol for s in stocks}
    nse = C.Nse()
    events = []                                         # (group, symbol, published, value)
    old = f"{C.NSE}/api/corporates-pit?index=equities&from_date=%s&to_date=%s"
    ins = {}
    nse.get(C.INSIDER_PAGE)

    def pit(m):
        return json.loads(nse.get(old % (m[0].strftime("%d-%m-%Y"), m[1].strftime("%d-%m-%Y"))).decode("utf-8", "replace")).get("data") or []

    def deals(a):
        return a[0], C.read_deals(nse, a[0], a[1], a[2])
    with ThreadPoolExecutor(3) as ex:
        for rows in ex.map(pit, months(dt.date(2025, 1, 1), dt.date(2026, 4, 30))):
            print("pit", len(rows), flush=True)
            for r in rows:
                if r["symbol"] not in sym:
                    continue
                side = C.insider_side(r.get("personCategory"), r.get("acqMode"), r.get("tdpTransactionType"))
                if side and "equity" in (r.get("secType") or "").lower():
                    d = C.nf.parse_time(r["date"])
                    k = (side, r["symbol"], d.date())
                    x = ins.setdefault(k, [d, {}])
                    x[0] = max(x[0], d)
                    x[1][(r["acqName"], r["secAcq"], r["acqfromDt"])] = C.number(r["secVal"])
        jobs = [(k, a, b) for k in ("bulk", "block") for a, b in months(dt.date(2025, 1, 1), dt.date.today())]
        for kind, rows in ex.map(deals, jobs):
            for c in C.deal_calls(rows, sym, kind):
                events.append((c["kind"], c["symbol"], C.parse(c["time"]), c["value"]))
    for (side, s, _), (d, v) in ins.items():
        events.append(("insider_buy" if side == "BUY" else "insider_sell", s, d, sum(v.values())))
    print("events", len(events), flush=True)
    tick = {s.nse_symbol: s.yahoo for s in stocks}
    data, err = many(list(tick.values()) + [BENCHMARK], "5y", workers=6)
    print("prices", len(data), "missing", len(err), flush=True)
    cal = [b[0] for b in data[BENCHMARK]["bars"] if b[0] >= "2024-12-01"]
    ix = {d: i for i, d in enumerate(cal)}
    px = {}
    for s, y in tick.items():
        o, c = [None] * len(cal), [None] * len(cal)
        for b in (data.get(y) or {}).get("bars", []):
            if b[0] in ix:
                o[ix[b[0]]], c[ix[b[0]]] = b[1], b[4]
        px[s] = (o, c)
    nb = {b[0]: b for b in data[BENCHMARK]["bars"]}

    def ret(s, i, h):
        o, c = px[s]
        if i + h - 1 >= len(cal) or not o[i] or not c[i + h - 1]:
            return None
        r = c[i + h - 1] / o[i] - 1
        return r if abs(r) < 1.5 else None              # an unadjusted split
    peer = {}

    def avg(i, h):
        if (i, h) not in peer:
            v = [x for x in (ret(s, i, h) for s in px) if x is not None]
            peer[i, h] = sum(v) / len(v) if v else None
        return peer[i, h]

    def entry(when):
        d = when.date().isoformat() if (when.hour, when.minute) < (9, 0) else (when.date() + dt.timedelta(days=1)).isoformat()
        return next((i for i, x in enumerate(cal) if x >= d), None)
    groups = {}
    for kind, s, when, v in events:
        i = entry(when)
        if i is None or i < 5 or s not in px:
            continue
        c = px[s][1]
        run = c[i - 1] / c[i - 6] - 1 if i >= 6 and c[i - 1] and c[i - 6] else 0
        half = "2025H1" if cal[i] < "2025-07" else "2025H2" if cal[i] < "2026" else "2026"
        lo = 1e6 if "insider" in kind else 1e7
        for name in [f"{kind} >= {C.crore(t)}" for t in (2.5e6, 1e7, 5e7, 1e8, 5e8, 1e9) if v >= t and t >= lo] + \
                ([f"{kind} >= {C.crore(1e7 if 'insider' in kind else 5e8)}, {half}"] if v >= (1e7 if 'insider' in kind else 5e8) else []) + \
                ([f"{kind} >= {C.crore(1e7 if 'insider' in kind else 5e8)}, stock {'up' if run > 0 else 'down'} before"] if v >= (1e7 if 'insider' in kind else 5e8) else []):
            groups.setdefault(name, set()).add((s, i))
    lines = ["# Karen event study", "", f"Sessions {cal[0]} to {cal[-1]}, {len(px)} stocks. Average return above the average stock of the list "
             f"(before costs of {200 * COST_PCT:.2f}% a round trip), share of cases above it, and t-statistic by month of entry.", "",
             "| Group | Cases | " + " | ".join(f"{h} sessions" for h in H) + " | NIFTY-relative 40 |", "|---|---|" + "---|" * (len(H) + 1)]
    for name in sorted(groups):
        ev, cells = groups[name], []
        for h in H:
            x = [(ret(s, i, h) - avg(i, h), cal[i][:7]) for s, i in ev if ret(s, i, h) is not None]
            if len(x) < 15:
                cells.append("-")
                continue
            v = [a for a, _ in x]
            by = {}
            for a, m in x:
                by.setdefault(m, []).append(a)
            mm = [sum(b) / len(b) for b in by.values()]
            t = st.mean(mm) / (st.stdev(mm) / len(mm) ** .5) if len(mm) > 2 and st.stdev(mm) else 0
            cells.append(f"{100 * st.mean(v):+.2f}% (med {100 * st.median(v):+.1f}, {100 * sum(a > 0 for a in v) / len(v):.0f}%, t {t:.1f})")
        n = [ret(s, i, 40) - (nb[cal[i + 39]][4] / nb[cal[i]][1] - 1) for s, i in ev if ret(s, i, 40) is not None]
        lines.append(f"| {name} | {len(ev)} | " + " | ".join(cells) + f" | {100 * st.mean(n):+.2f}% |" if n else f"| {name} | {len(ev)} |")
    print("\n".join(lines))


if __name__ == "__main__":
    sys.exit(main())
