"""Chain test on real sources, nothing saved outside the job: Karen's morning decision as of 07:40 today, fills at
today's open, then the end-of-day run."""
import json, os, sys, collections; sys.path.insert(0, ".")
import datetime as dt
from engine import run
from engine.config import IST
T = dt.datetime.now(IST).date().isoformat()
J = lambda f: json.load(open("docs/data/" + f))
def acct(tag):
    a = J("accounts/karen.json"); print("==", tag, "cash", a["cash"], "value", a.get("value"))
    for o in a["orders"]: print("  order", o["symbol"], o["side"], o["status"], o["fill_price"], o["stop_atr"], o["reason"], "|", o["note"])
    for s, p in a["positions"].items(): print("  pos", s, p["qty"], p["avg"], "stop", p["stop"], p.get("pnl_pct"))
    return a
notes = []
os.environ["PT_NOW"] = T + "T07:40:00"; run.run_karen(notes); print("notes", notes)
c = J("calls.json"); print(json.dumps(c["feeds"])); print(collections.Counter(x["kind"] for x in c["calls"]))
a = acct("morning")
for r in a["state"]["ranked"]: print("  ", r["points"], r["symbol"], r["action"], r["reason"], r.get("run_pct"), r["why"])
n = len(a["orders"]); run.run_karen(notes); assert len(J("accounts/karen.json")["orders"]) == n, "decided twice"
os.environ["PT_NOW"] = T + "T09:45:00"; run.main(["--mode", "intraday"]); acct("intraday")
if "--eod" in sys.argv:
    os.environ["PT_NOW"] = T + "T16:17:00"; run.main(["--mode", "eod"]); acct("eod")
    print("meta", J("meta.json")["notes"])
    for x in J("daily.json")["days"][0]["bots"]: print(x["key"], x.get("total_pct"), x["points"])
    print([(b["key"], b.get("note"), b["ret_pct"]) for b in J("review.json")["day"][0]["bots"]])
