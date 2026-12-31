# Paper Trader

A mock trading app for an NSE/BSE watchlist with two paper-trading bots that follow the same signals,
news check, stop-losses and sells: **Jarvis** (limited cash: Rs 1,00,000, up to 10 stocks, Rs 10,000 a buy)
and **Ultron** (from 17 Dec 2026, unlimited cash: every buy signal at Rs 20,000 a buy). Ultron's return is
profit divided by capital used (the most money it has had in shares at one time). The app shows each bot's
calls, holdings and P&L against NIFTY 50, with live prices on the Profiles page in market hours (display only).
From 24 Dec 2026 Jarvis picks differently from Ultron: it takes no R1 (reversal) buys, and when signals outnumber
its free places the stocks with the highest 6-month return go first (`BOT_SKIP_RULES`, `BOT_STRENGTH_DAYS` in
`engine/config.py`; tested in `engine/lineup_bt.py`). Jarvis was restarted from Rs 1,00,000 on 24 Dec 2026 so that its record belongs to the new rules alone; its 14 to 23 Dec
record is kept in `docs/data/archive/`.

On 31 Dec 2026 Jarvis, Ultron, Vision, Karen and Veronica were all restarted with no holdings (Rs 1,00,000 each; Ultron from nothing, as it borrows), so the
records count from 1 Jan 2027. The December records are kept in `docs/data/archive/`. Friday and Mark 7 had not traded yet.
Manual trading was removed in app 2.0; the old "My trades" data file is kept but not shown.
Paper money only. Not investment advice.

## How it fits together

```
phone app (docs/, GitHub Pages)  --reads-->  docs/data/*.json
        |                                        ^
        | writes orders/inbox/<id>.json          | engine commits results
        v   (GitHub API, token on the phone)     |
 orders.yml / paper-trader-schedule.yml  --->  python -m engine.run --mode ...
                ^
   paper-trader-clock.yml (on main) starts the schedule workflow at each time below
```

| Mode       | When (Mon-Fri, IST)            | What it does |
|------------|--------------------------------|--------------|
| `morning`  | 07:37                          | News for every stock (Google News, market feeds, NSE filings), `news.json`, Word report |
| `intraday` | 09:37-15:37, every 30 min      | Prices, fills open and after-market orders, stop-losses |
| `eod`      | 16:17                          | 1-year candles, EMA/RSI/MACD/ATR, signals R1-R3, bot exits and entries, equity curve |
| `orders`   | when the app sends an order    | Records the order; during market hours fills it at the latest price |
| `init`     | manual                         | First run: data and signals, empty accounts |

Every mode first records waiting orders and catches up a missed end-of-day run.

GitHub's cron timer turned out to be hours late, so the times above are kept by
`paper-trader-clock.yml` on `main`: a job that runs all the time (each run lasts about 5 h 40 min and
starts the next one), starts the schedule workflow at each time, checks `docs/data/meta.json` that the
run happened, and starts it again if not. The orders workflow restarts the clock if it ever stops.

## Layout

- `engine/` - Python engine (`config.py` holds every number: capital, charges, bot size, stop, holding period)
- `watchlist.csv` - the symbols (lists 2-7 from Kotak Neo, S = suggested)
- `docs/` - the installable web app; `docs/data/` - everything the engine writes
- `orders/inbox/` - order files from the app, deleted once processed

## App versions

Every change to the app, even a small patch, gets a new version number:

```
python3 .github/scripts/app_version.py 3.3.1 "What changed, in plain words"
```

This writes the number into `docs/app.js`, `docs/style.css`, `docs/index.html` and `docs/version.json`; the notes appear in
the app under More > What's new. The app compares itself with `version.json` when it opens, and installs a newer version
only once all three files carry it. The workflow `app-version.yml` fails if the app changed without a new number.

## Run locally

```
pip install -r requirements.txt
python -m engine.run --mode init
python -m http.server -d docs 8000   # then open http://localhost:8000
```

`PT_NOW=2026-12-15T09:40:00 python -m engine.run --mode intraday` fakes the clock for testing.

## Friday (third profile)

Friday starts with Rs 1,00,000 and makes at most one trade a day with all its cash, so profits compound.
After each close it scores the buy signals out of 100 and plans the best one (60 or more, Rs 80 crore a day
turnover, no red-flag, results or big news). The next day it buys from 9:45 when the price goes above the
9:15 to 9:45 high, and sells at +2%, at -1% (moved to the buy price once up 1%) or at 3:15 pm. It stays out
when NIFTY opens 1% down, India VIX is 20+ or up 15%, on the days in `docs/data/friday_events.json`, after
3 losses in a row (one day) and for the rest of a week that is down 4%. Code: `engine/friday.py`; settings
in `engine/config.py`. A GitHub Actions run on main (`paper-trader-friday.yml`) checks it every minute.

## Karen (outside calls)

Karen (from 22 Dec 2026, Rs 1,00,000, Rs 10,000 a buy, up to 10 stocks) ignores the chart signals. In the `morning`
run she reads insider-trading filings and bulk/block deals from NSE and broker rating changes from Google News
(`engine/calls.py`, saved in `docs/data/calls.json`), gives each stock points and buys at the open with 3 or more
(`engine/karen.py`; settings `KAREN_*` in `engine/config.py`). `engine/karen_study.py` is the past-data test
behind the rules.

## Self-correction

`engine/correct.py`, after each close. A bot that loses 5 trades in a row or falls 5% from its high corrects itself, without asking:

- Jarvis and Ultron change one rule from a fixed list (`MENU`), if it matches their own losing trades and did better in a replay of the last year. Every 20 sessions the change is checked again and undone if the bot would have done better without it.
- Karen and Friday buy at half size until two trades win or 20 sessions pass.
- Vision is left alone.

State and log: `docs/data/corrections.json`, shown in the app's Review. Off switch: `SELF_CORRECT = False` in `engine/config.py`. Past-data test: `engine/correct_study.py`, report in `docs/data/backtest/correction.md`.

## Market study (part of the review)

`engine/study.py` runs at the end of the end-of-day run and writes `docs/data/study.json`: gainers, losers, new 52-week
highs and lows (day, week, month, year; all stocks and NIFTY 50), the setups that were true before each top move, what
kept the bots out, and week-by-week counts of how often each setup led to a big gain or to nothing. The 5-year numbers in
`docs/data/study_past.json` come from `python -m engine.study --past`, which the workflow "Paper trader
self-study" runs whenever `engine/study.py` changes. The study only reads: it never changes a rule or places an order.
