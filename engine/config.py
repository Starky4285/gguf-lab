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
HISTORY_RANGE = "2y"                      # daily candles downloaded by the end-of-day run (the 200-day EMA needs more than 1y)

# Signal bot
BOT_TRADE_AMOUNT = 10_000.0               # rupees per new position
# Every-signal bot: same signals, news check, stop-losses and exits, but it buys every signal with no
# limit on stocks or money. Its return is measured on the most money it ever had invested.
EVERY_TRADE_AMOUNT = 20_000.0
BOT_MAX_POSITIONS = 10
# Jarvis's picking (since 24 Dec 2026; Ultron still buys every signal). It takes no R1 (reversal) buys, and when
# there are more signals than free slots the stocks with the highest 6-month return go first (the same order as
# "strongest against NIFTY"). In the past-data test of 22 Dec 2026 (engine/lineup_bt.py) this did better than the
# old order (R1, then R2, then R3, by volume) in both the last 4 years and the 5 years before them.
BOT_SKIP_RULES = ("R1",)
BOT_STRENGTH_DAYS = 126                   # sessions: about 6 months
STOP_ATR_MULT = 2.0                       # stop-loss = entry - 2 x ATR(14)
MAX_HOLD_DAYS = 20                        # sell after this many sessions
MIN_HOLD_FOR_EMA_EXIT = 3                 # sell when close < 20-day EMA after this many sessions

# Market filter: Jarvis and Ultron place no new buys while NIFTY closes below this EMA (exits go on as usual).
# In the 4-year backtest this turned the rules from a loss into a gain on both stock lists. 0 = off.
MARKET_FILTER_EMA = 50

# Vision (engine/vision.py): monthly momentum rotation, Rs 1 lakh
VISION_TOP = 10                           # stocks held, in equal amounts
VISION_KEEP = 20                          # a holding stays while it ranks in the top 20
VISION_SHORT, VISION_LONG = 126, 252      # sessions: about 6 and 12 months

# Karen (engine/karen.py): buys on outside calls - insider buying, fund deals and broker rating changes.
# The numbers come from the event study of 22 Dec 2026 (engine/karen_study.py): insider buying helped for about
# 20 sessions and then faded; fund buying was weak; selling by insiders or funds was NOT a warning.
KAREN_TRADE_AMOUNT = 10_000.0
KAREN_MAX_POSITIONS = 10
KAREN_MAX_NEW = 3                         # new buys a day, best scores first
KAREN_BUY_SCORE = 3                       # points needed to buy
KAREN_CALL_DAYS = 5                       # a call counts for this many calendar days
KAREN_INSIDER_MIN = 25e5                  # Rs 25 lakh of insider buying (net of insider selling)
KAREN_FUND_MIN = 50e7                     # Rs 50 crore of net fund buying
KAREN_POINTS = {"insider_buy": 3, "fund_buy": 2, "upgrade": 3, "initiate": 2, "target_raise": 1, "target_cut": -1, "downgrade": -3}
KAREN_MAX_RUN = 0.10                      # skip when the price is already up more than 10% since before the call
KAREN_MIN_TURNOVER = 5e7                  # Rs 5 crore a day (20 sessions)
KAREN_STOP_ATR = 3.0                      # wider stop than Jarvis: these trades need room
KAREN_HOLD_DAYS = 20                      # sold after this many sessions

# Veronica (engine/veronica.py): a model picks the stocks it expects to do best over the next 5 sessions.
# These numbers are the ones of the past-data test of 30 Dec 2026 (engine/nextday_check.py); change them and the
# test no longer describes the bot.
VERONICA_BUYS = 5                         # new buys a day, best scores first
VERONICA_HOLD = 5                         # sessions held; sold at the open after them
VERONICA_SLOTS = 25                       # most stocks held; each buy gets 1/25 of the account
VERONICA_MIN_TURNOVER = 25e7              # Rs 25 crore a day, 20-session average
VERONICA_MIN_PRICE = 50.0

# Mark 7 (engine/mark7.py): steady momentum, ranked at the first close of each month and sized by volatility.
# These numbers are the ones of the past-data test of 30 Dec 2026; the price and turnover limits are UNIVERSE_MIN_*.
MARK7_TOP = 15                            # stocks held
MARK7_KEEP = 30                           # a holding stays while it ranks in the top 30
MARK7_CAP = 0.10                          # most of the account in one stock
MARK7_INVEST = 0.98                       # most of the account in all stocks
MARK7_MAX_VOL = 0.60                      # yearly volatility (126 sessions)
MARK7_MIN_CHANGE = 0.02                   # a holding is not resized for less than 2% of the account
MARK7_START = "2026-12"                   # added in this month: the first ranking is at the first close of January 2027

# Wider stock list (engine/universe.py): besides the watchlist, the bots scan every NIFTY 500 stock that is
# liquid enough on the day. The app's watchlist and the morning news stay on the watchlist.
UNIVERSE = True
UNIVERSE_MIN_TURNOVER = 25e7              # Rs 25 crore a day, 20-session average
UNIVERSE_MIN_PRICE = 50.0                 # last close

# Friday: Rs 1 lakh, one trade a day with all its cash (compounding), in and out the same day.
# See engine/friday.py. Target and stop are starting values.
FRIDAY_CAPITAL = 100_000.0
# Same-day trades cost far less than delivery: STT is 0.025% on the sell side only (delivery: 0.1% both
# sides). About 0.05% per side covers STT, exchange, stamp duty, GST and a Rs 20 brokerage on Rs 1 lakh.
FRIDAY_COST_PCT = 0.0005
FRIDAY_TARGET = 0.02                      # sell at +2%
FRIDAY_STOP = 0.01                        # stop-loss at -1%
FRIDAY_BREAKEVEN_AT = 0.01                # once up 1%, the stop moves to the buy price
FRIDAY_MIN_SCORE = 60                     # out of 100; below this Friday holds cash
FRIDAY_MIN_TURNOVER = 80e7                # Rs 80 crore average daily turnover (20 sessions); was 100 crore until 18 Dec 2026
FRIDAY_NIFTY_GAP = 0.01                   # skip the day if NIFTY opens 1% or more down
FRIDAY_VIX_MAX = 20.0                     # skip when India VIX is at or above this
FRIDAY_VIX_JUMP = 0.15                    # or up 15% or more on the day
FRIDAY_LOSS_STREAK = 3                    # after 3 losing trades in a row, sit out one day
FRIDAY_WEEK_LOSS = 0.04                   # down 4% in a week: no more trades that week
FRIDAY_OR_END = dt.time(9, 45)            # opening range 9:15-9:45; buys from 9:45 on a break above its high
FRIDAY_ENTRY_UNTIL = dt.time(11, 0)       # no new buy after this
FRIDAY_EXIT = dt.time(15, 15)             # hard close

# News check (engine/newscheck.py): skip buys and sell holdings on red-flag headlines
NEWS_CHECK = True

# Self-correction (engine/correct.py): what a bot changes by itself when it keeps losing
SELF_CORRECT = True
CORRECT_STREAK = 5                        # losing trades in a row that start a correction
CORRECT_DROP = 0.05                       # or a fall of 5% from the account's high
CORRECT_SIZE = 0.5                        # new buys at half size while the brake is on
CORRECT_WAIT = 20                         # sessions: longest brake, and how often a fix is judged
CORRECT_WINDOW = 250                      # sessions of past candles a fix is checked on
CORRECT_MATCH = 3                         # of the last 10 losing trades, how many must share the mistake
CORRECT_EDGE = 0.2                        # a fix must add at least this many % a trade in the replay
CORRECT_MIN_TRADES = 40                   # with at least this many trades in it
CORRECT_MAX_FIXES = 2
CORRECT_BAN = 60                          # sessions before an undone fix may be tried again

INDICES = {"NIFTY 50": "^NSEI", "SENSEX": "^BSESN", "NIFTY BANK": "^NSEBANK"}
BENCHMARK = "^NSEI"
REPORT_KEEP_DAYS = 45
