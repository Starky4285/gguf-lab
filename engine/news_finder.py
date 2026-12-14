#!/usr/bin/env python3
"""
Morning stock news finder
=========================
Every run it:
  1. reads your stocks from watchlist.csv
  2. collects the last day's news for each one (Google News, market news feeds, NSE filings)
  3. adds the latest price, day change, 1-year return and distance from the 52-week high
  4. removes duplicate stories, tags them (Results, Order, Deal, Regulator ...) and scores them
  5. writes a Word report:  reports/Stock_News_YYYY-MM-DD.docx
  6. optionally sends the top headlines and the report to your phone on Telegram

Run it:
    python news_finder.py                    stock table sorted by share price (high to low)
    python news_finder.py --sort importance  stocks with the most important news first
    python news_finder.py --sort change      biggest movers first   (also: price_asc, news, return1y, name)
    python news_finder.py --lists 3,7,S      only these watchlists (S = the suggested stocks)
    python news_finder.py --hours 48         look back 48 hours instead of 30
    python news_finder.py --open             open the report when it is ready (Windows)
    python news_finder.py --all              also show stories already shown in an earlier report

Needs Python 3.9+ and one package:   pip install python-docx
(Without python-docx it writes an HTML report instead.)

watchlist.csv columns (edit it in Excel or Notepad):
    symbol    as shown in Kotak Neo
    exchange  NSE or BSE
    lists     which of your watchlists it is in (S = suggested)
    type      stock / etf / index / inactive   (inactive = skipped)
    search    words used to find news, e.g. "Hindustan Copper"   or   Zomato OR Blinkit
    yahoo     ticker used for the price, e.g. HINDCOPPER.NS (NSE) or 500325.BO (BSE code)
    note      anything you like

Optional - get the report on Telegram:
    1. In Telegram, open @BotFather, send /newbot and follow the steps. Copy the token it gives you.
    2. Send any message to your new bot, then open
       https://api.telegram.org/bot<TOKEN>/getUpdates  in a browser and copy the "chat":{"id": number.
    3. Put both below in TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID (or set them as environment
       variables NEWS_TG_TOKEN and NEWS_TG_CHAT).

Tags and the up/down arrows are keyword hints, not advice.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import difflib
import gzip
import html
import http.cookiejar
import json
import math
import os
import re
import sys
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from pathlib import Path
from xml.etree import ElementTree as ET

# ----------------------------------------------------------------------------------------------
# SETTINGS - change these if you like
# ----------------------------------------------------------------------------------------------
HERE = Path(__file__).resolve().parent
WATCHLIST_FILE = HERE / "watchlist.csv"
REPORT_DIR = HERE / "reports"
LOOKBACK_HOURS = 30            # morning run covers yesterday morning -> now
SORT_BY = "price"              # price | price_asc | importance | change | news | return1y | name
MAX_ITEMS_PER_STOCK = 5        # headlines kept per stock in the details section
TOP_STORIES = 15               # rows in the "Top stories" table
GOOGLE_DELAY_SECONDS = 1.0     # pause between Google News searches (be polite, avoid blocks)
USE_GOOGLE_NEWS = True
USE_MARKET_FEEDS = True
USE_NSE_FILINGS = True
USE_PRICES = True

# General market/business feeds. Headlines are kept only if they name one of your stocks.
# If a feed stops working the script notes it in the report and carries on.
MARKET_FEEDS = [
    ("Moneycontrol", "https://www.moneycontrol.com/rss/latestnews.xml"),
    ("Moneycontrol", "https://www.moneycontrol.com/rss/business.xml"),
    ("Moneycontrol", "https://www.moneycontrol.com/rss/buzzingstocks.xml"),
    ("Economic Times", "https://economictimes.indiatimes.com/markets/stocks/rssfeeds/2146842.cms"),
    ("Livemint", "https://www.livemint.com/rss/markets"),
    ("Business Standard", "https://www.business-standard.com/rss/markets-106.rss"),
    ("Inc42", "https://inc42.com/feed/"),
    ("Entrackr", "https://entrackr.com/feed/"),
]

MARKET_INDICES = [("Nifty 50", "^NSEI"), ("Sensex", "^BSESN"), ("Nifty Bank", "^NSEBANK")]

TELEGRAM_BOT_TOKEN = os.environ.get("NEWS_TG_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("NEWS_TG_CHAT", "")

# ----------------------------------------------------------------------------------------------
IST = dt.timezone(dt.timedelta(hours=5, minutes=30), "IST")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
NOTES: list[str] = []          # problems worth showing at the end of the report
LAST_CTX: dict = {}            # filled by main(); used by the paper-trader engine


def log(msg: str) -> None:
    line = f"{dt.datetime.now(IST):%H:%M:%S}  {msg}"
    try:
        print(line, flush=True)
    except UnicodeEncodeError:                      # old Windows consoles
        print(line.encode("ascii", "replace").decode(), flush=True)
    try:
        REPORT_DIR.mkdir(parents=True, exist_ok=True)
        with open(REPORT_DIR / "news_finder.log", "a", encoding="utf-8") as f:
            f.write(f"{dt.datetime.now(IST):%Y-%m-%d} {line}\n")
    except OSError:
        pass


# ----------------------------------------------------------------------------------------------
# Data
# ----------------------------------------------------------------------------------------------
@dataclass
class Stock:
    symbol: str
    exchange: str
    lists: list
    type: str
    search: str
    yahoo: str
    note: str
    terms: list = field(default_factory=list)
    price: float = None
    change_pct: float = None
    ret_1y: float = None
    from_high: float = None
    price_time: dt.datetime = None
    items: list = field(default_factory=list)

    @property
    def nse_symbol(self) -> str:
        y = self.yahoo.upper()
        return y[:-3] if y.endswith(".NS") else ""

    @property
    def top_score(self) -> float:
        return max((i.score for i in self.items), default=-99)


@dataclass
class Item:
    title: str
    url: str
    source: str
    published: dt.datetime
    origin: str                    # news | feed | filing
    sources: set = field(default_factory=set)
    tags: list = field(default_factory=list)
    mood: int = 0                  # +1 positive words, -1 negative words, 0 neutral
    score: float = 0.0
    in_title: bool = False
    roundup: bool = False
    seen_before: bool = False
    key: str = ""


# ----------------------------------------------------------------------------------------------
# Networking (standard library only)
# ----------------------------------------------------------------------------------------------
def _decode(resp) -> bytes:
    data = resp.read()
    enc = (resp.headers.get("Content-Encoding") or "").lower()
    if enc == "gzip" or data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    elif enc == "deflate":
        try:
            data = zlib.decompress(data)
        except zlib.error:
            data = zlib.decompress(data, -zlib.MAX_WBITS)
    return data


def http_get(url: str, headers: dict = None, timeout: int = 20, tries: int = 3, opener=None) -> bytes:
    h = {"User-Agent": UA, "Accept": "*/*", "Accept-Language": "en-IN,en;q=0.9",
         "Accept-Encoding": "gzip, deflate"}
    if headers:
        h.update(headers)
    last = None
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers=h)
            op = opener.open if opener else urllib.request.urlopen
            with op(req, timeout=timeout) as resp:
                return _decode(resp)
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (401, 403, 404):
                break
            time.sleep(2 + attempt * 3)       # 429 / 5xx: wait and retry
        except Exception as e:                  # timeouts, DNS, connection resets
            last = e
            time.sleep(1 + attempt * 2)
    raise RuntimeError(f"{type(last).__name__}: {last}")


def http_post(url: str, body: bytes, content_type: str, timeout: int = 60) -> bytes:
    req = urllib.request.Request(url, data=body, headers={"User-Agent": UA, "Content-Type": content_type})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return _decode(resp)


# ----------------------------------------------------------------------------------------------
# Text helpers
# ----------------------------------------------------------------------------------------------
_XML_BAD = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")


def clean(s: str) -> str:
    s = html.unescape(s or "")
    s = re.sub(r"<[^>]+>", " ", s)
    s = _XML_BAD.sub("", s)
    return re.sub(r"\s+", " ", s).strip()


def norm(s: str) -> str:
    s = s.lower().replace("’", "'").replace("‘", "'").replace("&amp;", "&")
    return re.sub(r"\s+", " ", s).strip()


def norm_key(title: str) -> str:
    t = norm(title)
    t = re.sub(r"[^a-z0-9 ]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def search_terms(search: str) -> list:
    """'"Kotak Bank" OR Kotak' -> ['kotak bank', 'kotak'] (used to check headlines)."""
    terms = []
    for part in re.split(r"\s+OR\s+", search or ""):
        quoted = re.findall(r'"([^"]+)"', part)
        if quoted:
            terms += quoted
        elif part.strip():
            terms.append(part.strip())
    return [norm(t) for t in terms if len(t.strip()) >= 2]


def mentions(title: str, terms: list) -> bool:
    t = norm(title)
    for term in terms:
        if re.search(r"(?<![a-z0-9])" + re.escape(term) + r"s?(?![a-z0-9])", t):
            return True
    return False


def parse_time(s: str):
    if not s:
        return None
    s = s.strip()
    try:
        d = parsedate_to_datetime(s)
    except (TypeError, ValueError, IndexError):
        d = None
    if d is None:
        try:
            d = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            for fmt in ("%Y-%m-%d %H:%M:%S", "%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M"):
                try:
                    d = dt.datetime.strptime(s, fmt)
                    break
                except ValueError:
                    continue
    if d is None:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=IST)               # Indian sites without a zone are on IST
    return d


def fmt_time(d) -> str:
    if not d:
        return ""
    d = d.astimezone(IST)
    today = dt.datetime.now(IST).date()
    if d.date() == today:
        return d.strftime("%H:%M")
    if d.date() == today - dt.timedelta(days=1):
        return "yday " + d.strftime("%H:%M")
    return d.strftime("%d %b %H:%M")


def fmt_pct(x, plus=True) -> str:
    if x is None:
        return "–"
    return f"{x * 100:+.1f}%" if plus else f"{x * 100:.1f}%"


def fmt_price(x) -> str:
    if x is None:
        return "–"
    if x >= 1000:
        return f"{x:,.0f}"
    return f"{x:,.2f}"


# ----------------------------------------------------------------------------------------------
# Tagging and scoring
# ----------------------------------------------------------------------------------------------
TAGS = [  # (tag, weight, pattern)
    ("Results", 3, r"\bq[1-4]\b|\bquarter(ly)?\b|\bresults?\b|\bearnings\b|\bnet profit\b|\bprofit (rises|jumps|falls|drops|up|down)|\brevenue\b|\bebitda\b|\bnet loss\b"),
    ("Deal", 3, r"\bacqui(re|res|red|ring|sition)\b|\bmerger\b|\bamalgamat|\bdemerg|\btakeover\b|\bopen offer\b|\bstake\b"),
    ("Regulator", 3, r"\bsebi\b|\brbi\b|\bpenalt(y|ies)\b|\bfined\b|\bprobe\b|\braids?\b|\bcbi\b|\benforcement directorate\b|\bcourt\b|\bnclt\b|\binsolvency\b|\btax demand\b|\bgst (notice|demand)\b|\bshow[- ]cause\b"),
    ("Order", 2, r"\border (win|worth|from|book|inflow)|\borders? worth\b|\bbags?\b|\bcontracts?\b|\bletter of (award|intent)\b|\bsecures?\b"),
    ("Fund raise", 2, r"\bqip\b|\bfund ?rais|\braises?\b.*\b(crore|cr|bn|billion|million)\b|\bpreferential\b|\bwarrants?\b|\brights issue\b|\bofs\b|\bblock deals?\b|\bbulk deals?\b|\bncds?\b"),
    ("Dividend/bonus", 2, r"\bdividend\b|\bbonus\b|\bstock split\b|\bsplit\b|\bbuyback\b|\brecord date\b"),
    ("Management", 2, r"\bceo\b|\bcfo\b|\bmanaging director\b|\bchairman\b|\bresign|\bappoint|\bsteps? down\b"),
    ("Restructuring", 2, r"\blay ?offs?\b|\bjob cuts?\b|\bcuts? [\d,]* ?jobs\b|\bshut(s|ting)? (down|operations)\b|\bexit(s|ing)? \d+|\bclosures?\b|\brestructur"),
    ("Broker view", 1, r"\btarget price\b|\btarget of\b|\b(buy|sell|hold) rating\b|\bupgrade[sd]?\b|\bdowngrade[sd]?\b|\boverweight\b|\bunderweight\b|\bbrokerages?\b|\bjefferies\b|\bmorgan stanley\b|\bclsa\b|\bgoldman\b|\bnomura\b|\bmotilal\b|\bicici securities\b|\bciti\b"),
    ("Surveillance", 2, r"\basm\b|\bgsm\b|\bsurveillance\b|\bupper circuit\b|\blower circuit\b|\btrade[- ]to[- ]trade\b"),
    ("Pledge", 2, r"\bpledge[sd]?\b|\bencumbrance\b"),
]
TAGS = [(t, w, re.compile(p, re.I)) for t, w, p in TAGS]

POS = re.compile(r"\b(surge[sd]?|soar(s|ed)?|jump(s|ed)?|rall(y|ies|ied)|gains?|rises?|rose|climb(s|ed)?|record high|"
                 r"all[- ]time high|beats?|upgrade[sd]?|wins?|bags?|secures?|approv(al|ed|es)|strong|robust|"
                 r"boost(s|ed)?|expands?|upper circuit|profit (rises|jumps|grows|up))\b", re.I)
NEG = re.compile(r"\b(falls?|fallen|fell|drop(s|ped)?|plunge[sd]?|slump(s|ed)?|tank(s|ed)?|crash(es|ed)?|"
                 r"decline[sd]?|slide[sd]?|slips?|loss(es)?|weak|miss(es|ed)?|downgrade[sd]?|cuts? target|"
                 r"penalt(y|ies)|fined|probe|raids?|resign(s|ed|ation)?|defaults?|fraud|pledge[sd]?|lay ?offs?|"
                 r"job cuts?|52[- ]week low|lower circuit|widens)\b", re.I)
ROUNDUP = re.compile(r"stocks to (watch|buy|sell)|stocks in (news|focus)|buzzing stocks|stock market (today|live|update)|"
                     r"share market (today|live)|\bsensex\b|\bnifty\b|market (live|wrap|update|closing)|top (gainers|losers)|"
                     r"price live|live updates|trade setup|closing bell|opening bell|pre-?market|stocks? recommendations?", re.I)
LOW_VALUE_FILING = re.compile(r"trading window|74\s?\(5\)|newspaper|loss of share certificate|duplicate share|"
                              r"investor (grievance|complaint)|certificate under|registrar|compliance certificate|"
                              r"esop|esos|allotment of equity shares under", re.I)


def tag_and_score(item: Item, stock: Stock, now: dt.datetime) -> None:
    title = item.title
    item.tags = [t for t, w, p in TAGS if p.search(title)]
    weight = max([w for t, w, p in TAGS if t in item.tags] or [0])
    pos, neg = len(POS.findall(title)), len(NEG.findall(title))
    if re.search(r"loss(es)? (narrow|shrink)", title, re.I):
        pos, neg = pos + 2, max(neg - 1, 0)
    item.mood = (pos > neg) - (neg > pos)
    item.in_title = item.origin == "filing" or mentions(title, stock.terms)
    item.roundup = bool(ROUNDUP.search(title))
    score = weight
    score += 2 if item.in_title else 0
    score += min(len(item.sources) - 1, 3)
    score += 1 if item.origin == "filing" else 0
    if item.published and (now - item.published) <= dt.timedelta(hours=12):
        score += 1
    if item.roundup:
        score -= 2
    if item.origin == "filing" and LOW_VALUE_FILING.search(title):
        score, item.tags = -9, []                   # routine filing: removed later
    item.score = score


# ----------------------------------------------------------------------------------------------
# Watchlist
# ----------------------------------------------------------------------------------------------
def load_watchlist(path: Path, only_lists: set, include_inactive: bool) -> list:
    if not path.exists():
        sys.exit(f"Watchlist not found: {path}")
    stocks, seen = [], set()
    with open(path, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            sym = (row.get("symbol") or "").strip().upper()
            if not sym or sym.startswith("#") or sym in seen:
                continue
            lists = [x.strip().upper() for x in re.split(r"[ ,;]+", row.get("lists") or "") if x.strip()]
            typ = (row.get("type") or "stock").strip().lower()
            if only_lists and not (set(lists) & only_lists):
                continue
            if typ == "inactive" and not include_inactive:
                continue
            seen.add(sym)
            exch = (row.get("exchange") or "NSE").strip().upper()
            yahoo = (row.get("yahoo") or "").strip() or (sym + (".NS" if exch == "NSE" else ".BO"))
            search = (row.get("search") or "").strip()
            stocks.append(Stock(sym, exch, lists, typ, search, yahoo, (row.get("note") or "").strip(),
                                terms=search_terms(search)))
    return stocks


# ----------------------------------------------------------------------------------------------
# Sources
# ----------------------------------------------------------------------------------------------
def parse_feed(xml_bytes: bytes, default_source: str) -> list:
    """Returns [(title, url, source, published)] for RSS 2.0 or Atom feeds."""
    out = []
    root = ET.fromstring(xml_bytes)
    atom = "{http://www.w3.org/2005/Atom}"
    for it in root.iter("item"):
        title = clean(it.findtext("title"))
        src_el = it.find("source")
        source = clean(src_el.text) if src_el is not None and src_el.text else default_source
        if source and title.endswith(" - " + source):
            title = title[: -len(" - " + source)].strip()
        out.append((title, (it.findtext("link") or "").strip(), source,
                    parse_time(it.findtext("pubDate") or it.findtext("{http://purl.org/dc/elements/1.1/}date"))))
    for en in root.iter(atom + "entry"):
        link = en.find(atom + "link")
        out.append((clean(en.findtext(atom + "title")), link.get("href") if link is not None else "",
                    default_source, parse_time(en.findtext(atom + "published") or en.findtext(atom + "updated"))))
    return [o for o in out if o[0]]


def google_news(stock: Stock, hours: int) -> list:
    days = max(1, math.ceil(hours / 24))
    q = f"{stock.search} when:{days}d"
    url = ("https://news.google.com/rss/search?q=" + urllib.parse.quote_plus(q) + "&hl=en-IN&gl=IN&ceid=IN:en")
    return [Item(t, u, s or "Google News", p, "news", {s or "Google News"})
            for t, u, s, p in parse_feed(http_get(url), "Google News")]


def market_feeds() -> list:
    rows = []
    for name, url in MARKET_FEEDS:
        try:
            rows += parse_feed(http_get(url, tries=2), name)
        except Exception as e:
            NOTES.append(f"Feed not reachable today: {name} ({url}) - {e}")
            log(f"  feed failed: {name}: {e}")
    return rows


def nse_filings(stocks: list, hours: int) -> dict:
    """NSE corporate announcements for the period, grouped by NSE symbol."""
    wanted = {s.nse_symbol for s in stocks if s.nse_symbol}
    if not wanted:
        return {}
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    page = {"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"}
    http_get("https://www.nseindia.com/", headers=page, opener=opener, tries=2)
    http_get("https://www.nseindia.com/companies-listing/corporate-filings-announcements",
             headers=page, opener=opener, tries=1)
    now = dt.datetime.now(IST)
    frm = (now - dt.timedelta(hours=hours)).strftime("%d-%m-%Y")
    url = ("https://www.nseindia.com/api/corporate-announcements?index=equities"
           f"&from_date={frm}&to_date={now:%d-%m-%Y}")
    api = {"Accept": "application/json, text/plain, */*", "X-Requested-With": "XMLHttpRequest",
           "Referer": "https://www.nseindia.com/companies-listing/corporate-filings-announcements"}
    data = json.loads(http_get(url, headers=api, opener=opener, tries=2).decode("utf-8", "replace"))
    if isinstance(data, dict):
        data = data.get("data") or data.get("rows") or []
    out = {}
    for row in data:
        sym = str(row.get("symbol", "")).upper()
        if sym not in wanted:
            continue
        subject = clean(row.get("desc") or row.get("subject") or "Announcement")
        detail = clean(row.get("attchmntText") or row.get("smIndustry") or "")
        title = subject if not detail else f"{subject}: {detail}"
        if len(title) > 220:
            title = title[:217].rsplit(" ", 1)[0] + "..."
        link = row.get("attchmntFile") or (
            "https://www.nseindia.com/get-quotes/equity?symbol=" + urllib.parse.quote(sym))
        when = parse_time(row.get("sort_date") or row.get("an_dt") or row.get("dt") or "")
        out.setdefault(sym, []).append(Item(title, link, "NSE filing", when, "filing", {"NSE filing"}))
    return out


def yahoo_prices(ticker: str) -> dict:
    last_err = None
    for host in ("query1", "query2"):
        url = (f"https://{host}.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(ticker, safe='')}"
               "?range=1y&interval=1d&includePrePost=false")
        try:
            data = json.loads(http_get(url, tries=2).decode("utf-8"))
            res = data["chart"]["result"][0]
            q = res["indicators"]["quote"][0]
            bars = [(t, c) for t, c in zip(res.get("timestamp") or [], q.get("close") or []) if c]
            if len(bars) < 2:
                raise ValueError("no price data")
            highs = [h for h in (q.get("high") or []) if h] or [c for _, c in bars]
            last_t, last = bars[-1]
            return {"price": last,
                    "change_pct": last / bars[-2][1] - 1,
                    "ret_1y": last / bars[0][1] - 1 if len(bars) > 200 else None,
                    "from_high": last / max(highs) - 1,
                    "price_time": dt.datetime.fromtimestamp(last_t, IST)}
        except Exception as e:
            last_err = e
    raise RuntimeError(str(last_err))


# ----------------------------------------------------------------------------------------------
# Merge, de-duplicate, filter
# ----------------------------------------------------------------------------------------------
def similar(a: str, b: str) -> bool:
    if a == b:
        return True
    if difflib.SequenceMatcher(None, a, b).ratio() >= 0.82:
        return True
    wa, wb = set(a.split()), set(b.split())
    return bool(wa and wb) and len(wa & wb) / len(wa | wb) >= 0.7


def add_items(stock: Stock, new_items: list, since: dt.datetime) -> None:
    for it in new_items:
        it.title = clean(it.title)
        if not it.title or (it.published and it.published < since):
            continue
        it.key = norm_key(it.title)
        for old in stock.items:
            if similar(old.key, it.key):
                old.sources |= it.sources
                if it.origin == "filing":
                    old.origin = "filing"
                if it.published and (not old.published or it.published < old.published):
                    old.published = it.published
                break
        else:
            stock.items.append(it)


def apply_seen_cache(stocks: list, show_all: bool) -> None:
    path = REPORT_DIR / "seen_headlines.json"
    today = dt.datetime.now(IST).date().isoformat()
    try:
        cache = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cache = {}
    for s in stocks:
        for it in s.items:
            k = f"{s.symbol}|{it.key[:90]}"
            if cache.get(k, today) < today:
                it.seen_before = True
            cache.setdefault(k, today)
        if not show_all:
            s.items = [i for i in s.items if not i.seen_before]
    cutoff = (dt.datetime.now(IST).date() - dt.timedelta(days=10)).isoformat()
    cache = {k: v for k, v in cache.items() if v >= cutoff}
    try:
        path.write_text(json.dumps(cache), encoding="utf-8")
    except OSError:
        pass


# ----------------------------------------------------------------------------------------------
# Sorting
# ----------------------------------------------------------------------------------------------
def sort_stocks(stocks: list, how: str) -> list:
    big = 1e18
    keys = {
        "price": lambda s: -(s.price if s.price is not None else -big),
        "price_asc": lambda s: s.price if s.price is not None else big,
        "importance": lambda s: (-s.top_score, -len(s.items), s.symbol),
        "change": lambda s: -(abs(s.change_pct) if s.change_pct is not None else -1),
        "news": lambda s: (-len(s.items), -s.top_score),
        "return1y": lambda s: -(s.ret_1y if s.ret_1y is not None else -big),
        "name": lambda s: s.symbol,
    }
    return sorted(stocks, key=keys.get(how, keys["price"]))


def top_stories(stocks: list, n: int, per_stock: int = 2) -> list:
    pool = [(it, s) for s in stocks if s.type == "stock" for it in s.items if it.in_title and it.score >= 3]
    pool.sort(key=lambda p: (-p[0].score, -(p[0].published.timestamp() if p[0].published else 0)))
    picked, keys, count = [], [], {}
    for it, s in pool:
        if count.get(s.symbol, 0) >= per_stock or any(similar(it.key, k) for k in keys):
            continue
        picked.append((it, s))
        keys.append(it.key)
        count[s.symbol] = count.get(s.symbol, 0) + 1
        if len(picked) >= n:
            break
    return picked


# ----------------------------------------------------------------------------------------------
# Word report
# ----------------------------------------------------------------------------------------------
MOOD = {1: "▲", -1: "▼", 0: ""}
GREEN, RED, GREY, BLUE, HEAD_FILL = "1B7F3B", "B42318", "666666", "1F4E79", "DCE6F1"


def write_docx(path: Path, ctx: dict) -> Path:
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.opc.constants import RELATIONSHIP_TYPE
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Inches, Pt, RGBColor

    doc = Document()
    zoom = doc.settings.element.find(qn("w:zoom"))          # keep the file strictly valid for Word
    if zoom is not None and zoom.get(qn("w:percent")) is None:
        zoom.set(qn("w:percent"), "100")
    sec = doc.sections[0]
    sec.orientation = WD_ORIENT.PORTRAIT
    sec.page_width, sec.page_height = Inches(8.27), Inches(11.69)            # A4
    for side in ("left_margin", "right_margin"):
        setattr(sec, side, Inches(0.6))
    sec.top_margin = sec.bottom_margin = Inches(0.6)
    usable = 8.27 - 1.2

    def set_font(style, size, color=None, bold=None):
        style.font.name, style.font.size = "Calibri", Pt(size)
        if color:
            style.font.color.rgb = RGBColor.from_string(color)
        if bold is not None:
            style.font.bold = bold
        rfonts = style.element.rPr.rFonts
        for attr in ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme", "w:cstheme"):
            if rfonts.get(qn(attr)) is not None:
                del rfonts.attrib[qn(attr)]
        rfonts.set(qn("w:eastAsia"), "Calibri")

    set_font(doc.styles["Normal"], 10.5)
    doc.styles["Normal"].paragraph_format.space_after = Pt(3)
    for name, size in (("Title", 20), ("Heading 1", 14), ("Heading 2", 11.5)):
        s = doc.styles[name]
        set_font(s, size, BLUE, bold=True)
        s.paragraph_format.space_before = Pt(10 if name != "Title" else 0)
        s.paragraph_format.space_after = Pt(4)
        s.paragraph_format.keep_with_next = True

    def run(p, text, bold=False, color=None, size=None, italic=False):
        r = p.add_run(_XML_BAD.sub("", str(text)))
        r.bold, r.italic = bold, italic
        if color:
            r.font.color.rgb = RGBColor.from_string(color)
        if size:
            r.font.size = Pt(size)
        return r

    def link(p, url, text, size=None, bold=False):
        if not url:
            return run(p, text, bold=bold, size=size)
        r_id = p.part.relate_to(url, RELATIONSHIP_TYPE.HYPERLINK, is_external=True)
        h = OxmlElement("w:hyperlink")
        h.set(qn("r:id"), r_id)
        r = OxmlElement("w:r")
        rpr = OxmlElement("w:rPr")
        if bold:
            rpr.append(OxmlElement("w:b"))
        c = OxmlElement("w:color")
        c.set(qn("w:val"), BLUE)
        rpr.append(c)
        if size:
            sz = OxmlElement("w:sz")
            sz.set(qn("w:val"), str(int(size * 2)))
            rpr.append(sz)
        u = OxmlElement("w:u")
        u.set(qn("w:val"), "single")
        rpr.append(u)
        r.append(rpr)
        t = OxmlElement("w:t")
        t.text = clean(text)
        t.set(qn("xml:space"), "preserve")
        r.append(t)
        h.append(r)
        p._p.append(h)

    def table(headers, widths):
        t = doc.add_table(rows=1, cols=len(headers))
        t.style = doc.styles["Table Grid"]
        t.alignment = WD_TABLE_ALIGNMENT.CENTER
        t.autofit = False
        for i, w in enumerate(widths):
            t.columns[i].width = Inches(w)
        trpr = t.rows[0]._tr.get_or_add_trPr()
        rh = OxmlElement("w:tblHeader")
        rh.set(qn("w:val"), "true")
        trpr.append(rh)
        for i, h in enumerate(headers):
            cell = t.rows[0].cells[i]
            cell.width = Inches(widths[i])
            shd = OxmlElement("w:shd")
            shd.set(qn("w:val"), "clear")
            shd.set(qn("w:color"), "auto")
            shd.set(qn("w:fill"), HEAD_FILL)
            cell._tc.get_or_add_tcPr().append(shd)
            p = cell.paragraphs[0]
            run(p, h, bold=True, size=9)
        return t

    def new_row(t, widths):
        cells = t.add_row().cells
        for i, w in enumerate(widths):
            cells[i].width = Inches(w)
            pf = cells[i].paragraphs[0].paragraph_format
            pf.space_after = Pt(0)
        return cells

    def pct_run(p, x, size=9):
        color = None if x is None else (GREEN if x > 0 else RED if x < 0 else None)
        run(p, fmt_pct(x), color=color, size=size)

    now, stocks = ctx["now"], ctx["stocks"]
    doc.add_paragraph(f"Stock news – {now:%a %d %b %Y}, {now:%H:%M}", style="Title")
    p = doc.add_paragraph()
    run(p, ctx["summary"], color=GREY, size=9.5)
    p = doc.add_paragraph()
    run(p, "▲ / ▼ = positive / negative words in the headline · Tags = type of news · Score favours results, "
           "deals, regulators and orders. These are hints, not advice – read the story before acting.",
        color=GREY, size=8.5, italic=True)
    if ctx["indices"]:
        p = doc.add_paragraph()
        for i, (name, d) in enumerate(ctx["indices"]):
            run(p, ("   " if i else "") + f"{name} {fmt_price(d['price'])} ", bold=True, size=10)
            pct_run(p, d["change_pct"], size=10)

    # Top stories ---------------------------------------------------------------------------
    doc.add_paragraph("Top stories", style="Heading 1")
    tops = ctx["top"]
    if tops:
        w = [0.28, 1.05, 3.62, 1.12, 1.0]
        t = table(["", "Stock", "Headline", "Source · time", "Tags"], w)
        for it, s in tops:
            c = new_row(t, w)
            run(c[0].paragraphs[0], MOOD[it.mood] or "–", size=9,
                color=GREEN if it.mood > 0 else RED if it.mood < 0 else GREY)
            p0 = c[1].paragraphs[0]
            run(p0, s.symbol, bold=True, size=9)
            run(c[1].add_paragraph(), f"{fmt_price(s.price)}  ", size=8.5)
            pct_run(c[1].paragraphs[1], s.change_pct, size=8.5)
            link(c[2].paragraphs[0], it.url, it.title, size=9)
            extra = f" (+{len(it.sources) - 1} more)" if len(it.sources) > 1 else ""
            run(c[3].paragraphs[0], f"{it.source}{extra}", size=8.5)
            run(c[3].add_paragraph(), fmt_time(it.published), size=8.5, color=GREY)
            run(c[4].paragraphs[0], ", ".join(it.tags) or "–", size=8.5)
    else:
        run(doc.add_paragraph(), "No major stories in this period.", italic=True, color=GREY)

    # Stock table ---------------------------------------------------------------------------
    doc.add_paragraph(f"Your stocks – sorted by {ctx['sort_label']}", style="Heading 1")
    w = [1.38, 0.72, 0.62, 0.62, 0.62, 0.45, 2.66]
    t = table(["Stock (lists)", "Price ₹", "Day", "1 year", "Off high", "News", "Top headline"], w)
    for s in ctx["ordered"]:
        c = new_row(t, w)
        p0 = c[0].paragraphs[0]
        run(p0, s.symbol, bold=True, size=9)
        run(p0, f"  ({','.join(s.lists)})", size=8, color=GREY)
        run(c[1].paragraphs[0], fmt_price(s.price), size=9)
        pct_run(c[2].paragraphs[0], s.change_pct)
        pct_run(c[3].paragraphs[0], s.ret_1y)
        run(c[4].paragraphs[0], fmt_pct(s.from_high), size=9)
        run(c[5].paragraphs[0], str(len(s.items)) if s.items else "–", size=9)
        if s.items:
            best = max(s.items, key=lambda i: i.score)
            ttl = best.title if len(best.title) <= 95 else best.title[:92].rsplit(" ", 1)[0] + "..."
            link(c[6].paragraphs[0], best.url, ttl, size=8.5)
        else:
            run(c[6].paragraphs[0], "", size=8.5)

    # Details -------------------------------------------------------------------------------
    with_news = [s for s in ctx["ordered"] if s.items]
    if with_news:
        doc.add_paragraph("All headlines by stock", style="Heading 1")
    for s in with_news:
        h = doc.add_paragraph(style="Heading 2")
        run(h, f"{s.symbol}  ")
        run(h, f"₹{fmt_price(s.price)}  ", size=10, color=GREY)
        if s.change_pct is not None:
            run(h, fmt_pct(s.change_pct), size=10, color=GREEN if s.change_pct > 0 else RED)
        if s.note:
            run(doc.add_paragraph(), s.note, size=8.5, color=GREY, italic=True)
        for it in sorted(s.items, key=lambda i: (-i.score, -(i.published.timestamp() if i.published else 0)))[:ctx["per_stock"]]:
            p = doc.add_paragraph(style="List Bullet")
            p.paragraph_format.space_after = Pt(2)
            if it.mood:
                run(p, MOOD[it.mood] + " ", color=GREEN if it.mood > 0 else RED, size=9.5)
            link(p, it.url, it.title, size=10)
            meta = f"  — {it.source}"
            if len(it.sources) > 1:
                meta += f" +{len(it.sources) - 1}"
            meta += f", {fmt_time(it.published)}" if it.published else ""
            if it.tags:
                meta += "  · " + ", ".join(it.tags)
            run(p, meta, size=8.5, color=GREY)

    quiet = [s.symbol for s in ctx["ordered"] if not s.items]
    if quiet:
        doc.add_paragraph("No new headlines", style="Heading 1")
        run(doc.add_paragraph(), ", ".join(quiet), size=9, color=GREY)

    doc.add_paragraph("Notes", style="Heading 1")
    for n in ctx["notes"]:
        p = doc.add_paragraph(style="List Bullet")
        run(p, n, size=8.5, color=GREY)

    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(path))
    return path


def write_html(path: Path, ctx: dict) -> Path:
    """Fallback when python-docx is not installed."""
    e = html.escape
    rows = []
    for it, s in ctx["top"]:
        rows.append(f"<tr><td>{MOOD[it.mood]}</td><td><b>{e(s.symbol)}</b></td><td><a href='{e(it.url)}'>"
                    f"{e(it.title)}</a></td><td>{e(it.source)} {e(fmt_time(it.published))}</td>"
                    f"<td>{e(', '.join(it.tags))}</td></tr>")
    srows = []
    for s in ctx["ordered"]:
        best = max(s.items, key=lambda i: i.score) if s.items else None
        srows.append(f"<tr><td><b>{e(s.symbol)}</b> ({e(','.join(s.lists))})</td><td>{fmt_price(s.price)}</td>"
                     f"<td>{fmt_pct(s.change_pct)}</td><td>{fmt_pct(s.ret_1y)}</td><td>{fmt_pct(s.from_high)}</td>"
                     f"<td>{len(s.items) or '–'}</td><td>"
                     + (f"<a href='{e(best.url)}'>{e(best.title)}</a>" if best else "") + "</td></tr>")
    doc = f"""<!DOCTYPE html><html><head><meta charset='utf-8'><title>Stock news</title>
<style>body{{font-family:Calibri,Arial,sans-serif;max-width:1000px;margin:auto;padding:12px}}
table{{border-collapse:collapse;width:100%}}td,th{{border:1px solid #ccc;padding:4px;font-size:14px}}</style></head><body>
<h1>Stock news – {ctx['now']:%a %d %b %Y %H:%M}</h1><p>{e(ctx['summary'])}</p>
<h2>Top stories</h2><table><tr><th></th><th>Stock</th><th>Headline</th><th>Source</th><th>Tags</th></tr>{''.join(rows)}</table>
<h2>Your stocks – sorted by {e(ctx['sort_label'])}</h2><table><tr><th>Stock</th><th>Price ₹</th><th>Day</th><th>1 year</th>
<th>Off high</th><th>News</th><th>Top headline</th></tr>{''.join(srows)}</table>
<h2>Notes</h2><ul>{''.join('<li>' + e(n) + '</li>' for n in ctx['notes'])}</ul></body></html>"""
    path = path.with_suffix(".html")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(doc, encoding="utf-8")
    return path


# ----------------------------------------------------------------------------------------------
# Telegram (optional)
# ----------------------------------------------------------------------------------------------
def send_telegram(ctx: dict, report: Path) -> None:
    if not (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID):
        return
    base = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}"
    lines = [f"<b>Stock news {ctx['now']:%d %b %H:%M}</b>"]
    for it, s in ctx["top"][:10]:
        lines.append(f"{MOOD[it.mood] or '•'} <b>{html.escape(s.symbol)}</b> {fmt_pct(s.change_pct)} – "
                     f"<a href=\"{html.escape(it.url)}\">{html.escape(it.title[:140])}</a>")
    text = "\n".join(lines)[:4000]
    try:
        body = urllib.parse.urlencode({"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "HTML",
                                       "disable_web_page_preview": "true"}).encode()
        http_post(base + "/sendMessage", body, "application/x-www-form-urlencoded")
        boundary = uuid.uuid4().hex
        parts = [f"--{boundary}\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n{TELEGRAM_CHAT_ID}\r\n".encode(),
                 (f"--{boundary}\r\nContent-Disposition: form-data; name=\"document\"; filename=\"{report.name}\"\r\n"
                  "Content-Type: application/octet-stream\r\n\r\n").encode(),
                 report.read_bytes(), f"\r\n--{boundary}--\r\n".encode()]
        http_post(base + "/sendDocument", b"".join(parts), f"multipart/form-data; boundary={boundary}")
        log("Sent to Telegram")
    except Exception as e:
        log(f"Telegram failed: {e}")


# ----------------------------------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------------------------------
SORT_LABELS = {"price": "share price (high to low)", "price_asc": "share price (low to high)",
               "importance": "importance of today's news", "change": "size of the last day's move",
               "news": "number of headlines", "return1y": "1-year return", "name": "symbol"}


def main(argv=None) -> Path:
    ap = argparse.ArgumentParser(description="Morning news for your watchlist")
    ap.add_argument("--sort", default=SORT_BY, choices=list(SORT_LABELS))
    ap.add_argument("--hours", type=int, default=LOOKBACK_HOURS)
    ap.add_argument("--lists", default="", help="e.g. 3,7,S")
    ap.add_argument("--max-per-stock", type=int, default=MAX_ITEMS_PER_STOCK)
    ap.add_argument("--watchlist", default=str(WATCHLIST_FILE))
    ap.add_argument("--no-prices", action="store_true")
    ap.add_argument("--no-nse", action="store_true")
    ap.add_argument("--no-feeds", action="store_true")
    ap.add_argument("--all", action="store_true", help="include stories shown in earlier reports")
    ap.add_argument("--include-inactive", action="store_true")
    ap.add_argument("--open", action="store_true", help="open the report when done")
    a = ap.parse_args(argv)
    NOTES.clear()

    now = dt.datetime.now(IST)
    since = now - dt.timedelta(hours=a.hours)
    only = {x.strip().upper() for x in a.lists.split(",") if x.strip()}
    stocks = load_watchlist(Path(a.watchlist), only, a.include_inactive)
    log(f"Loaded {len(stocks)} symbols from {a.watchlist}")

    # 1. Prices ---------------------------------------------------------------------------------
    indices = []
    if USE_PRICES and not a.no_prices:
        log("Fetching prices ...")

        def fetch(s):
            try:
                for k, v in yahoo_prices(s.yahoo).items():
                    setattr(s, k, v)
            except Exception as e:
                return s.symbol, str(e)
            return s.symbol, None

        with ThreadPoolExecutor(max_workers=4) as pool:
            failed = [sym for sym, err in pool.map(fetch, stocks) if err]
        if failed:
            NOTES.append(f"No price for {len(failed)}: {', '.join(failed)} (check the yahoo column in watchlist.csv).")
        for name, tick in MARKET_INDICES:
            try:
                indices.append((name, yahoo_prices(tick)))
            except Exception:
                pass

    # 2. Google News per stock ------------------------------------------------------------------
    if USE_GOOGLE_NEWS:
        searchable = [s for s in stocks if s.search and s.type != "index"]
        log(f"Searching Google News for {len(searchable)} stocks ...")
        g_fail = []
        for n, s in enumerate(searchable, 1):
            try:
                add_items(s, google_news(s, a.hours), since)
            except Exception as e:
                g_fail.append(s.symbol)
                log(f"  {s.symbol}: {e}")
            if n % 20 == 0:
                log(f"  {n}/{len(searchable)}")
            time.sleep(GOOGLE_DELAY_SECONDS)
        if g_fail:
            NOTES.append(f"Google News search failed for {len(g_fail)}: {', '.join(g_fail[:30])}"
                         + (" ..." if len(g_fail) > 30 else ""))

    # 3. Market feeds ---------------------------------------------------------------------------
    if USE_MARKET_FEEDS and not a.no_feeds:
        log("Reading market news feeds ...")
        for title, url, source, pub in market_feeds():
            for s in stocks:
                if s.terms and s.type == "stock" and mentions(title, s.terms):
                    add_items(s, [Item(title, url, source, pub, "feed", {source})], since)

    # 4. NSE filings ----------------------------------------------------------------------------
    if USE_NSE_FILINGS and not a.no_nse:
        log("Reading NSE filings ...")
        try:
            by_sym = nse_filings(stocks, a.hours)
            for s in stocks:
                add_items(s, by_sym.get(s.nse_symbol, []), since)
            log(f"  filings for {len(by_sym)} of your stocks")
        except Exception as e:
            NOTES.append(f"NSE filings were not reachable this run ({e}). News sites usually carry big filings too.")
            log(f"  NSE failed: {e}")

    # 5. Score, trim, de-duplicate across runs --------------------------------------------------
    for s in stocks:
        for it in s.items:
            tag_and_score(it, s, now)
        # drop weak items that do not even name the company, keep the strongest per stock
        s.items = [i for i in s.items if (i.in_title or i.score >= 2) and i.score > -9]
        cap = 3 if s.type == "etf" else max(a.max_per_stock * 2, 8)
        s.items = sorted(s.items, key=lambda i: -i.score)[:cap]
    apply_seen_cache(stocks, a.all)

    ordered = sort_stocks(stocks, a.sort)
    n_news = sum(1 for s in stocks if s.items)
    n_items = sum(len(s.items) for s in stocks)
    ptime = max((s.price_time for s in stocks if s.price_time), default=None)
    summary = (f"{len(stocks)} symbols · {n_news} with news · {n_items} headlines from the last {a.hours} hours"
               + (f" · prices: close of {ptime:%d %b}" if ptime else "")
               + ("" if a.all else " · stories already shown in an earlier report are hidden"))
    NOTES.append("Sources: Google News search, market news feeds (Moneycontrol, ET, Mint, Business Standard, "
                 "Inc42, Entrackr) and NSE corporate filings. Prices: Yahoo Finance daily data.")
    global LAST_CTX
    ctx = {"now": now, "stocks": stocks, "ordered": ordered, "top": top_stories(stocks, TOP_STORIES),
           "summary": summary, "indices": indices, "notes": NOTES, "per_stock": a.max_per_stock,
           "sort_label": SORT_LABELS[a.sort]}

    # 6. Report ---------------------------------------------------------------------------------
    out = REPORT_DIR / f"Stock_News_{now:%Y-%m-%d}.docx"
    try:
        out = write_docx(out, ctx)
    except ImportError:
        log("python-docx is not installed (pip install python-docx) - writing HTML instead")
        out = write_html(out, ctx)
    except PermissionError:
        out = write_docx(out.with_name(f"Stock_News_{now:%Y-%m-%d_%H%M}.docx"), ctx)   # file open in Word
    LAST_CTX = ctx
    log(f"Report ready: {out}")
    send_telegram(ctx, out)
    if a.open and hasattr(os, "startfile"):
        os.startfile(str(out))
    return out


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        log("FAILED:\n" + traceback.format_exc())
        sys.exit(1)
