"""Paper trader clock.

GitHub's own timer (cron) for scheduled workflows is best-effort: on 15 Dec 2026 the 07:37 news run started
19 hours late and only one 30-minute price run happened in market hours. Runs started with
workflow_dispatch start within seconds, so this job keeps time itself and starts the engine workflow
(paper-trader-schedule.yml) at each slot.

Each slot is checked against docs/data/meta.json on the paper-trader branch, so a slot that was missed
(the engine run was cancelled, failed, or the clock was restarted) is started again, and a slot that
already ran is not repeated. Only the latest missed price run is made up, not every missed one.

The job lasts about 5 hours 40 minutes (GitHub stops jobs at 6 hours), then starts the next clock run
and ends, so the clock keeps going day and night. If two clock runs are going, the newer one stops.

Times are IST, Monday to Friday:
  07:37            morning  news scan, Word report, pre-open news check
  09:37 to 15:37   intraday every 30 minutes: prices, order fills, stop-losses
  16:17            eod      candles, indicators, signals, the bot's orders for the next open
  09:25 to 15:00   Friday's watcher (paper-trader-friday.yml) is kept running: started at 09:25 and
                   started again if it stops early (at most 3 times a day). It ends by itself at 15:20,
                   or as soon as Friday has nothing left to do that day.
"""
import datetime as dt
import json
import os
import sys
import time
import urllib.error
import urllib.request

IST = dt.timezone(dt.timedelta(hours=5, minutes=30), "IST")
REPO = os.environ["GITHUB_REPOSITORY"]
TOKEN = os.environ["GH_TOKEN"]
RUN_ID = int(os.environ.get("GITHUB_RUN_ID", "0"))
CLOCK_WORKFLOW = "paper-trader-clock.yml"
ENGINE_WORKFLOW = "paper-trader-schedule.yml"
FRIDAY_WORKFLOW = "paper-trader-friday.yml"
FRIDAY_FROM, FRIDAY_UNTIL = dt.time(9, 25), dt.time(15, 0)
FRIDAY_MAX_STARTS = 3
DATA_BRANCH = "paper-trader"
RUN_SECONDS = int(os.environ.get("CLOCK_RUN_SECONDS", str(5 * 3600 + 40 * 60)))
RETRY_AFTER = 12 * 60          # start a slot's run again if it has not shown up in meta.json by then
MAX_TRIES = 3


def log(msg):
    print(f"{dt.datetime.now(IST):%d %b %H:%M:%S} {msg}", flush=True)


def api(method, path, body=None, raw=False):
    req = urllib.request.Request(
        f"https://api.github.com/repos/{REPO}/{path}", method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {TOKEN}", "X-GitHub-Api-Version": "2022-11-28",
                 "Accept": "application/vnd.github.raw+json" if raw else "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = r.read()
    return data.decode() if raw else (json.loads(data) if data else None)


def dispatch(workflow, inputs=None, tries=4):
    for i in range(tries):
        try:
            api("POST", f"actions/workflows/{workflow}/dispatches", {"ref": "main", "inputs": inputs or {}})
            return True
        except (urllib.error.URLError, OSError) as e:
            log(f"Could not start {workflow} {inputs or ''}: {e}")
            time.sleep(10 * (i + 1))
    return False


def last_runs():
    """When each engine mode last finished, from meta.json on the data branch. None if unreadable."""
    try:
        meta = json.loads(api("GET", f"contents/docs/data/meta.json?ref={DATA_BRANCH}", raw=True))
        return {k: dt.datetime.fromisoformat(v) for k, v in (meta.get("runs") or {}).items()}
    except Exception as e:                                  # noqa: BLE001 - try again next round
        log(f"Could not read meta.json: {e}")
        return None


def at(day, hh, mm):
    return dt.datetime.combine(day, dt.time(hh, mm), IST)


def slots(day):
    """(mode, start, done_after, valid_until) for one weekday."""
    if day.weekday() >= 5:
        return []
    out = [("morning", at(day, 7, 37), at(day, 7, 27), at(day, 15, 30))]
    t = at(day, 9, 37)
    while t <= at(day, 15, 37):
        out.append(("intraday", t, t - dt.timedelta(minutes=5), t + dt.timedelta(minutes=30)))
        t += dt.timedelta(minutes=30)
    nxt = day + dt.timedelta(days=1)
    while nxt.weekday() >= 5:
        nxt += dt.timedelta(days=1)
    out.append(("eod", at(day, 16, 17), at(day, 15, 45), at(nxt, 7, 0)))
    return out


def due(now):
    """Slots that should have run by now and are still worth running, oldest first.
    For price runs only the latest one counts (an older missed one has nothing left to do)."""
    found = []
    for back in (3, 2, 1, 0):
        for s in slots(now.date() - dt.timedelta(days=back)):
            if s[1] <= now < s[3]:
                found.append(s)
    intraday = [s for s in found if s[0] == "intraday"]
    return [s for s in found if s[0] != "intraday"] + intraday[-1:]


def next_start(now):
    starts = [s[1] for d in range(0, 4) for s in slots(now.date() + dt.timedelta(days=d)) if s[1] > now]
    return min(starts)


def other_clock_running():
    """True if an older clock run is still going after waiting a few minutes (a hand-over takes seconds)."""
    for _ in range(12):
        try:
            runs = api("GET", f"actions/workflows/{CLOCK_WORKFLOW}/runs?status=in_progress&per_page=20")["workflow_runs"]
        except Exception as e:                              # noqa: BLE001
            log(f"Could not list clock runs: {e}")
            return False
        older = [r["id"] for r in runs if r["id"] < RUN_ID]
        newer = [r["id"] for r in runs if r["id"] > RUN_ID]
        if newer and not older:
            return False                                    # we are the older one: keep going
        if not older:
            return False
        log(f"Waiting for clock run {older[0]} to finish")
        time.sleep(20)
    return True


def friday_window(now):
    return now.weekday() < 5 and FRIDAY_FROM <= now.time() < FRIDAY_UNTIL


def ensure_friday(now, started_today):
    """Start Friday's watcher if no run of it is going and none finished well today."""
    if not friday_window(now) or started_today.get(now.date(), 0) >= FRIDAY_MAX_STARTS:
        return
    try:
        runs = api("GET", f"actions/workflows/{FRIDAY_WORKFLOW}/runs?per_page=20")["workflow_runs"]
    except Exception as e:                                  # noqa: BLE001 - try again next round
        log(f"Could not list Friday runs: {e}")
        return
    since = dt.datetime.combine(now.date(), dt.time(9, 0), IST)
    today = [r for r in runs if dt.datetime.fromisoformat(r["created_at"].replace("Z", "+00:00")) >= since]
    if any(r["status"] != "completed" for r in today):
        return                                              # one is running or queued
    if any(r["conclusion"] == "success" for r in today):
        return                                              # it finished its day
    n = started_today.get(now.date(), 0)
    log("Starting Friday's watcher" + (f" again (start {n + 1})" if n else ""))
    if dispatch(FRIDAY_WORKFLOW, {"mode": "watch"}):
        started_today[now.date()] = n + 1


def main():
    started = time.monotonic()
    if other_clock_running():
        log("Another clock run is going. This one stops.")
        return 0
    log("Clock started")
    tries = {}                                              # slot start -> (tries, last try time)
    friday_starts = {}                                      # day -> watcher runs started
    while True:
        now = dt.datetime.now(IST)
        ensure_friday(now, friday_starts)
        if time.monotonic() - started > RUN_SECONDS:
            log("Handing over to a new clock run")
            return 0 if dispatch(CLOCK_WORKFLOW) else 1
        pending = due(now)
        runs = last_runs() if pending else {}
        wait = None
        if runs is None:
            wait = 60
        else:
            for mode, start, done_after, _ in pending:
                if runs.get(mode) and runs[mode] >= done_after:
                    continue
                n, last = tries.get(start, (0, None))
                if last and (now - last).total_seconds() < RETRY_AFTER:
                    wait = 60                               # started, waiting for it to finish
                    break
                if n >= MAX_TRIES:
                    continue
                log(f"Starting {mode} for {start:%d %b %H:%M}" + (f" (try {n + 1})" if n else ""))
                dispatch(ENGINE_WORKFLOW, {"mode": mode})
                tries[start] = (n + 1, now)
                wait = 60
                break                                       # one at a time, so none cancels another
        if wait is None:
            wait = (next_start(now) - now).total_seconds() + 5
            if friday_window(now) or (now.weekday() < 5 and now.time() < FRIDAY_FROM):
                nxt = dt.datetime.combine(now.date(), FRIDAY_FROM, IST)
                wait = min(wait, 300 if friday_window(now) else max(5, (nxt - now).total_seconds() + 5))
        left = RUN_SECONDS - (time.monotonic() - started)
        time.sleep(max(5, min(wait, left + 1)))


if __name__ == "__main__":
    sys.exit(main())
