"""Trains Veronica's model on everything NSE has published so far and saves it in engine/models/.

    python -m engine.nextday_nse ...                        builds nse.json.gz (workflow nextday-nse.yml)
    python -m engine.veronica_train nse.json.gz [workers]

Three models that differ only in their random seed; the bot averages them. Same inputs, target and settings as the
"best 5 sessions" model of the past-data test (engine/nextday_bt.py, engine/nextday_check.py), which was refitted every
January on earlier years only. Do the same here: run this again each January. It also writes the first list of liquid
stocks (docs/data/veronica_universe.json) and the scores of the last day, to check the live bot against.
"""
import gzip
import json
import multiprocessing as mp
import sys
from concurrent.futures import ProcessPoolExecutor

import numpy as np

from .config import VERONICA_MIN_TURNOVER
from .nextday_bt import G, load
from .util import save, stamp
from .veronica import KEEP_DAYS, LIST, MODELS

SEEDS = (7, 8, 9)
TARGET = "hold 5 from open"


def train(seed):
    import lightgbm as lgb
    ok, yr = G["ok"], G["yr"]
    x = np.where(ok, G["R"][TARGET], np.nan)
    lab = (x - np.nanmean(x, 1, keepdims=True)).clip(-0.1, 0.1).astype(np.float32)
    tr = ok & ~np.isnan(G["nxt"]) & (yr >= 2012)[:, None] & ~np.isnan(lab)
    X = lambda m: np.column_stack([f[m] for f in G["F"].values()])       # noqa: E731
    p = dict(objective="regression", learning_rate=0.05, num_leaves=31, min_data_in_leaf=500, feature_fraction=0.5, bagging_fraction=0.5, bagging_freq=1,
             lambda_l2=10, max_bin=63, num_threads=1, verbosity=-1, seed=seed)
    b = lgb.train(p, lgb.Dataset(X(tr), lab[tr], feature_name=list(G["F"])), 150)
    MODELS.mkdir(exist_ok=True)
    b.save_model(str(MODELS / f"veronica-{seed}.txt"))
    last = ok[-1]
    return seed, int(tr.sum()), b.predict(X(np.r_[np.zeros((len(ok) - 1, ok.shape[1]), bool), last[None]]))


def main(path, workers=3):
    load(path)
    with ProcessPoolExecutor(int(workers), mp_context=mp.get_context("fork")) as ex:
        out = list(ex.map(train, SEEDS))
    last = G["ok"][-1]
    sc = np.mean([p for _, _, p in out], 0)
    names = [n for n, k in zip(G["names"], last) if k]
    save(MODELS / "veronica.json", {"trained": stamp(), "data_to": G["days"][-1], "rows": out[0][1], "seeds": list(SEEDS), "target": TARGET, "inputs": list(G["F"])})
    save("nextday-test/veronica-reference.json", {"day": G["days"][-1], "scores": {n: round(float(s), 6) for n, s in zip(names, sc)},
                                                    "inputs": {n: {f: (None if np.isnan(v[-1, k]) else round(float(v[-1, k]), 5)) for f, v in G["F"].items()} for k, n in enumerate(G["names"]) if last[k]}})
    doc = json.load(gzip.open(path, "rt", encoding="utf-8"))
    end = max(b[-1][0] for b in doc["bars"].values())
    days = sorted({x[0] for b in doc["bars"].values() for x in b[-40:]})
    cut = days[-21] if len(days) > 21 else days[0]
    stocks = {}
    for s, b in doc["bars"].items():
        hit = [x[0] for x in b[-25:] if x[0] >= cut and x[4] * x[5] >= VERONICA_MIN_TURNOVER]
        if hit:
            stocks[s] = {"last": hit[-1], "name": s}
    save(LIST, {"stocks": dict(sorted(stocks.items())), "read": [end], "updated": stamp()})
    print(json.dumps({"rows": out[0][1], "data_to": G["days"][-1], "prices_to": end, "scored": len(names), "list": len(stocks), "keep_days": KEEP_DAYS,
                      "top": sorted(zip(sc.round(4).tolist(), names), reverse=True)[:10]}))


if __name__ == "__main__":
    main(*sys.argv[1:])
