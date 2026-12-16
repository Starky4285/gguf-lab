"""Settings for the paper-trading engine. Change numbers here, not in the code."""
import datetime as dt
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"                      # GitHub Pages serves this folder (the app)
DATA = DOCS / "data"                      # everything the app reads
BARS = DATA / "bars"                      # daily candles, one file per stock
ACCOUNTS = DATA / "accounts"              # bot.json and mine.json
REPORTS = DATA / "reports"                # daily Word news reports
INBOX = ROOT / "orders" / "inbox"         # the app drops order files here
WATCHLIST_CSV = ROOT / "watchlist.csv"

IST = dt.timezone(dt.timedelta(hours=5, minutes=30), "IST")
MARKET_OPEN = dt.time(9, 15)
MARKET_CLOSE = dt.time(15, 30)
BARS_FINAL_AFTER = dt.time(15, 45)        # a day's candle counts as complete after this

# Dummy money
START_CAPITAL = 100_000.0
COST_PCT = 0.0012                         # per side: STT, exchange, SEBI, stamp duty, GST (approx.)

# Signal bot
BOT_TRADE_AMOUNT = 10_000.0               # rupees per new position
# Every-signal bot: same signals, news check, stop-losses and exits, but it buys every signal with no
# limit on stocks or money. Its return is measured on the most money it ever had invested.
EVERY_TRADE_AMOUNT = 20_000.0
BOT_MAX_POSITIONS = 10
STOP_ATR_MULT = 2.0                       # stop-loss = entry - 2 x ATR(14)
MAX_HOLD_DAYS = 20                        # sell after this many sessions
MIN_HOLD_FOR_EMA_EXIT = 3                 # sell when close < 20-day EMA after this many sessions

# News check (engine/newscheck.py): skip buys and sell holdings on red-flag headlines
NEWS_CHECK = True

INDICES = {"NIFTY 50": "^NSEI", "SENSEX": "^BSESN", "NIFTY BANK": "^NSEBANK"}
BENCHMARK = "^NSEI"
REPORT_KEEP_DAYS = 45
