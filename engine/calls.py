"""Outside calls: what company insiders, big funds and brokers did or said (docs/data/calls.json).

Three sources, all free:
  insider - insider-trading disclosures filed with NSE (SEBI PIT Regulation 7): promoters, directors and key
            managers buying or selling their own company's shares in the open market. ESOPs, gifts, off-market
            transfers, pledges and preferential issues are left out, because nobody chose to buy at the market price.
  fund    - NSE bulk and block deals: mutual funds, insurers and foreign funds. Purchases and sales by all funds in
            one stock on one day are netted, so a swap between two funds counts as nothing. Trading firms and
            individuals are ignored: most of them buy and sell the same shares within the day.
  broker  - rating and target changes by any broker, read from Google News headlines. A repeated "buy" is stored
            for reading but scores nothing: only a change of view counts.

This module only collects. engine/karen.py decides what to do with the calls.
"""
import csv
import datetime as dt
import http.cookiejar
import io
import json
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor

from . import news_finder as nf
from .config import DATA, IST
from .newscheck import TICKER
from .util import load, now, parse, r2, save, stamp

FILE = DATA / "calls.json"
KEEP_DAYS = 60
NSE = "https://www.nseindia.com"
INSIDER_PAGE = NSE + "/companies-listing/corporate-filings-insider-trading"
DEALS_PAGE = NSE + "/report-detail/display-bulk-and-block-deals"


# ------------------------------------------------------------------------------------------------
# NSE
# ------------------------------------------------------------------------------------------------
class Nse:
    """NSE's site answers its data addresses once a normal page has set the cookies."""

    def __init__(self):
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.ready = False

    def get(self, url, referer=INSIDER_PAGE):
        if not self.ready:
            nf.http_get(INSIDER_PAGE, headers={"Accept": "text/html"}, opener=self.op, tries=3)
            self.ready = True
        return nf.http_get(url, headers={"Accept": "*/*", "Referer": referer}, opener=self.op, tries=3, timeout=40)


def number(s):
    try:
        return float(str(s).replace(",", "").strip())
    except ValueError:
        return 0.0


def crore(x):
    return f"Rs {x / 1e7:,.1f} crore" if x >= 1e7 else f"Rs {x / 1e5:,.0f} lakh"


# -- insiders --------------------------------------------------------------------------------------
INSIDER = re.compile(r"promoter|director|kmp|key manage", re.I)


def insider_side(category, mode, txn):
    """'BUY' or 'SELL' for an open-market trade by a promoter, director or key manager, else None."""
    if not INSIDER.search(category or ""):
        return None
    m, t = (mode or "").lower(), (txn or "").lower()
    if "market" not in m or "off" in m:
        return None
    if "purchase" in m or t.startswith(("buy", "acqui")):
        return "BUY"
    if "sale" in m or t.startswith(("sell", "sale", "dispos")):
        return "SELL"
    return None


def parse_disclosure(xml_bytes):
    """Rows of one insider disclosure (XBRL): one dict per person and transaction."""
    rows = {}
    for el in ET.fromstring(xml_bytes).iter():
        ref = el.get("contextRef")
        if ref:
            rows.setdefault(ref, {})[el.tag.rsplit("}", 1)[-1]] = (el.text or "").strip()

    def pick(r, *words):
        for k, v in r.items():
            if all(w in k.lower() for w in words):
                return v
        return ""
    out = []
    for r in rows.values():
        if not pick(r, "categoryofperson"):
            continue
        out.append({"who": pick(r, "nameoftheperson") or pick(r, "name", "person"), "category": pick(r, "categoryofperson"),
                    "mode": pick(r, "modeof"), "txn": pick(r, "transactiontype"), "type": pick(r, "typeofinstrument"),
                    "qty": number(pick(r, "acquiredordisposed", "numberofsecurity")),
                    "value": number(pick(r, "acquiredordisposed", "valueofsecurity"))})
    return out


def insider_calls(nse, symbols, since, seen):
    """New disclosures since `since` (a date) for `symbols`. `seen` holds the filings already read."""
    url = (f"{NSE}/api/corporates-pit-gg?index=equities&from_date={since:%d-%m-%Y}&to_date={now():%d-%m-%Y}")
    rows = json.loads(nse.get(url).decode("utf-8", "replace")).get("data") or []
    todo = [r for r in rows if r.get("symbol") in symbols and r.get("xmlFileName") and str(r.get("appId")) not in seen]

    def one(r):
        try:
            link = r["xmlFileName"].replace("nsearchives.nseindia.in", "nsearchives.nseindia.com")
            return r, parse_disclosure(nf.http_get(link, tries=2))
        except Exception:                               # noqa: BLE001 - read again by the next run
            return r, None
    out, failed = [], 0
    with ThreadPoolExecutor(4) as ex:
        for r, people in ex.map(one, todo):
            if people is None:
                failed += 1
                continue
            seen.add(str(r["appId"]))
            when = nf.parse_time(r.get("broadcastDateTime")) or now()
            sums = {}
            for p in people:
                side = insider_side(p["category"], p["mode"], p["txn"])
                if side and p["value"] > 0 and "equity" in (p["type"] or "equity").lower():
                    s = sums.setdefault(side, {"value": 0.0, "qty": 0.0, "who": []})
                    s["value"] += p["value"]
                    s["qty"] += p["qty"]
                    if p["who"] and p["who"] not in s["who"]:
                        s["who"].append(p["who"])
            for side, s in sums.items():
                # the same trade is sometimes filed twice (a revision, or by two people): same id, kept once
                out.append({"id": f"insider:{r['symbol']}:{side}:{when:%Y%m%d}:{int(s['qty'])}", "source": "insider",
                            "kind": "insider_buy" if side == "BUY" else "insider_sell", "symbol": r["symbol"], "time": stamp(when),
                            "value": r2(s["value"]), "who": ", ".join(s["who"][:3]),
                            "text": f"Insider {'bought' if side == 'BUY' else 'sold'} {crore(s['value'])} in the market"
                                    + (f" ({', '.join(s['who'][:2])})" if s["who"] else ""),
                            "url": r.get("ixbrl") or INSIDER_PAGE})
    return out, len(rows), failed


# -- bulk and block deals --------------------------------------------------------------------------
FUND = re.compile(
    r"\b(MUTUAL FUND|MF|FUNDS?|INSURANCE|ASSURANCE|PENSION|PROVIDENT|SUPERANNUATION|ENDOWMENT|SOVEREIGN|INVESTMENT AUTHORITY"
    r"|MONETARY AUTHORITY|GOVERNMENT|ODI|ETF|UCITS|SICAV|GOLDMAN SACHS|MORGAN STANLEY|SOCIETE GENERALE|BNP PARIBAS|CITIGROUP|BOFA"
    r"|MERRILL LYNCH|NOMURA|UBS|HSBC|VANGUARD|BLACKROCK|ISHARES|FIDELITY|JPMORGAN|J P MORGAN|BARCLAYS|DEUTSCHE|CLSA|ABERDEEN|ABRDN"
    r"|AMUNDI|INVESCO|SCHRODERS?|WELLINGTON|T ROWE|CAPITAL GROUP|TEMASEK|GIC|NORGES|WARBURG|SBI LIFE|HDFC LIFE|ICICI PRUDENTIAL)\b", re.I)


def deal_calls(rows, symbols, kind):
    """One call per stock and day: what all the funds together bought minus what they sold."""
    net = {}
    for r in rows:
        r = {(k or "").strip().lower(): (v or "").strip() for k, v in r.items()}
        sym, who = r.get("symbol", ""), r.get("client name", "")
        if sym not in symbols or not FUND.search(who):
            continue
        try:
            day = dt.datetime.strptime(r["date"].title(), "%d-%b-%Y").date()
        except (KeyError, ValueError):
            continue
        qty, price = number(r.get("quantity traded")), number(next((v for k, v in r.items() if k.startswith("trade price")), 0))
        side = 1 if (r.get("buy/sell") or r.get("buy / sell") or "").upper().startswith("B") else -1
        d = net.setdefault((sym, day), {"value": 0.0, "who": {1: [], -1: []}})
        d["value"] += side * qty * price
        if who.title() not in d["who"][side]:
            d["who"][side].append(who.title())
    out = []
    for (sym, day), d in net.items():
        v = d["value"]
        if abs(v) < 1e7:
            continue
        side = 1 if v > 0 else -1
        out.append({"id": f"fund:{sym}:{day}:{kind}", "source": "fund", "kind": "fund_buy" if v > 0 else "fund_sell", "symbol": sym,
                    "time": stamp(dt.datetime.combine(day, dt.time(18, 0), IST)), "value": r2(abs(v)), "who": ", ".join(d["who"][side][:3]),
                    "text": f"Funds {'bought' if v > 0 else 'sold'} {crore(abs(v))} net in a {kind} deal ({', '.join(d['who'][side][:2])})",
                    "url": DEALS_PAGE})
    return out


def read_deals(nse, kind, start, end):
    url = (f"{NSE}/api/historicalOR/bulk-block-short-deals?optionType={kind}_deals&from={start:%d-%m-%Y}&to={end:%d-%m-%Y}&csv=true")
    return list(csv.DictReader(io.StringIO(nse.get(url, DEALS_PAGE).decode("utf-8-sig", "replace"))))


# -- brokers ---------------------------------------------------------------------------------------
HOUSES = [(n, re.compile(r"(?<![a-z0-9])(" + p + r")(?![a-z0-9])", re.I)) for n, p in [
    ("Motilal Oswal", r"motilal oswal( financial services)?|motilal|mofsl"), ("Kotak", r"kotak (institutional( equities)?|securities|equities)|kie|kotak(?=\s+(upgrades?|downgrades?|initiates?|raises?|cuts?|sees|says|maintains?|retains?))"),
    ("ICICI Securities", r"icici (securities|sec|direct)|i-sec"), ("HDFC Securities", r"hdfc (securities|sec)"),
    ("Axis", r"axis (securities|capital|direct)"), ("Jefferies", "jefferies"), ("CLSA", "clsa"), ("Nomura", "nomura"),
    ("Morgan Stanley", "morgan stanley"), ("Goldman Sachs", r"goldman( sachs)?"), ("JPMorgan", r"jp ?morgan|j\.? ?p\.? morgan"),
    ("Citi", r"citi(group)?"), ("UBS", "ubs"), ("HSBC", "hsbc"), ("BofA", r"bofa( securities)?|bank of america"), ("Macquarie", "macquarie"),
    ("Bernstein", "bernstein"), ("Investec", "investec"), ("Nuvama", "nuvama"), ("Emkay", r"emkay( global)?"), ("JM Financial", r"jm fin(ancial)?"),
    ("Antique", r"antique( stock broking)?"), ("Elara", r"elara( capital| securities)?"), ("Ambit", r"ambit( capital)?"),
    ("Prabhudas Lilladher", r"prabhudas( lilladher)?|pl capital"), ("Sharekhan", r"sharekhan|mirae asset sharekhan"), ("Yes Securities", "yes securities"),
    ("Anand Rathi", "anand rathi"), ("Choice", r"choice (broking|institutional( equities)?|equity)"), ("Geojit", "geojit"),
    ("Nirmal Bang", "nirmal bang"), ("Systematix", "systematix"), ("IIFL", r"iifl (capital|securities)"), ("SBI Securities", r"sbi (securities|cap(s|ital)?( securities)?)"),
    ("Equirus", "equirus"), ("DAM Capital", "dam capital"), ("Centrum", "centrum"), ("Phillip", r"phillip ?capital"), ("Avendus", "avendus( spark)?"),
    ("Aditya Birla", r"aditya birla (capital|money)"), ("Deutsche", r"deutsche( bank)?"), ("Barclays", "barclays"), ("Incred", r"incred( equities)?"),
    ("Keynote", "keynote"), ("LKP", r"lkp( securities)?"), ("BOB Capital", r"bob ?caps?|bob capital")]]
_POSITIVE = r"(buy|add|accumulate|outperform|overweight)"
_NEGATIVE = r"(sell|reduce|underperform|underweight)"
_UP, _DOWN = r"(rais\w+|hik\w+|lift\w*|increas\w+|ups)", r"(cuts?|cutting|lower\w*|slash\w*|trim\w*|reduc(es|ed|ing)|paring|pares?)"
_TARGET = r"(target( price)?s?|price targets?|tp)"
KINDS = [(k, re.compile(p, re.I)) for k, p in [
    ("downgrade", r"\bdowngrad\w*|\binitiat\w*\b.{0,60}\b" + _NEGATIVE + r"\b|\b(cuts?|lowers?)\b.{0,25}\bto\s+['\"‘“]?(sell|reduce|hold|neutral|underperform|underweight)\b"),
    ("upgrade", r"\bupgrad(e|es|ed|ing)\b"),
    ("initiate", r"\b(initiat\w+|starts?|begins?|assumes?)\b.{0,60}\b" + _POSITIVE + r"\b|\b" + _POSITIVE + r"\b.{0,30}\binitiat\w+"),
    ("target_cut", r"\b" + _DOWN + r"\b.{0,40}\b" + _TARGET + r"\b|\b" + _TARGET + r"\s+(price\s+)?(is\s+|was\s+)?(cut|lowered|slashed|trimmed|reduced)\b"),
    ("target_raise", r"\b" + _UP + r"\b.{0,40}\b" + _TARGET + r"\b|\b" + _TARGET + r"\s+(price\s+)?(is\s+|was\s+)?(raised|hiked|lifted|increased)\b"),
    ("view", r"\b" + _TARGET + r"\b|\b(buy|sell|hold|reduce|add)\b.{0,12}\b(rating|call|recommendation)\b|\b(retains?|maintains?|reiterates?|keeps?)\b"
             r"|\bupside\b")]]
BROKER_WORDS = re.compile(r"\b(brokerages?|brokers?|analysts?)\b", re.I)
CREDIT = re.compile(r"\b(crisil|icra|care ratings?|careedge|india ratings|ind-ra|fitch|moody'?s|s&p global|acuite|brickwork|credit rating|esg)\b", re.I)
FOREIGN = re.compile(r"[$€£¥₩]|\b(won|yen|thb|hk\$|nasdaq|nyse|wall street)\b", re.I)
MARKET = re.compile(r"\b(nifty|sensex)\b|\b(up|down)grad\w*\s+(india|indian)\b", re.I)          # a view on the market, not on a stock
ON_EXCHANGE = re.compile(r"\b(on|at)\s+(the\s+)?(bse|nse)\b|\b(bse|nse)\s*:\s*\S+|\bnse,\s*bse\b", re.I)
TO_HOLD = re.compile(r"\bto\s+['\"‘“]?(hold|neutral|equal[- ]weight|market ?perform|sell|reduce)\b", re.I)
QUERIES = ['"target price" brokerage (buy OR upgrade OR downgrade) shares', 'upgrades stock to buy (Jefferies OR CLSA OR Nomura OR UBS OR Citi OR HSBC) shares India',
           'downgrades stock (Jefferies OR CLSA OR Nomura OR UBS OR Citi OR Kotak) shares India', 'brokerage "initiates" buy target shares NSE',
           '"raises target" OR "hikes target" brokerage shares India', '"cuts target" OR "target cut" brokerage shares India',
           '("Motilal Oswal" OR "ICICI Securities" OR "HDFC Securities" OR "Kotak Institutional") (upgrades OR downgrades OR initiates)',
           '("Morgan Stanley" OR "Goldman Sachs" OR JPMorgan OR Macquarie OR Bernstein) (upgrades OR downgrades OR initiates) India stock',
           '(Nuvama OR Emkay OR "JM Financial" OR Antique OR Elara OR Ambit OR Investec) (upgrades OR downgrades OR initiates OR target)',
           '"brokerage calls" OR "brokerage radar" stocks today India', '"share price target" brokerage hikes OR upgrades OR downgrades']


def match_stock(title, stocks):
    """The one stock a headline is about, or None (also None when it names several)."""
    t = ON_EXCHANGE.sub(" ", TICKER.sub(" ", title))
    for _, rx in HOUSES:                                # "Motilal Oswal" and "ICICI Securities" are speaking, not the subject
        t = rx.sub(" ", t)
    hits = []
    for s in stocks:
        for term in s.terms:
            if nf.mentions(t, [term]):
                hits.append((term, s.symbol))
    hits = [(a, s) for a, s in hits if not any(a != b and a in b for b, _ in hits)]     # "Tata Motors" inside "Tata Motors PV"
    syms = {s for _, s in hits}
    return syms.pop() if len(syms) == 1 else None


def _kinds(text):
    return [k for k, rx in KINDS if rx.search(text)]


def broker_kind(title, terms=()):
    """(kind, broker) for a headline with a broker's view on a stock, else None. `terms` are the stock's names:
    in "Nomura upgrades Chalet to Buy, raises targets for ITC Hotels" each stock gets what its own part says."""
    if FOREIGN.search(title) or CREDIT.search(title) or MARKET.search(title):
        return None
    houses = [n for n, rx in HOUSES if rx.search(title)]
    if not houses and not BROKER_WORDS.search(title):
        return None
    own = [k for part in re.split(r"[,;]\s|\s(?:but|while)\s", title) if nf.mentions(part, terms) for k in _kinds(part) if k != "view"]
    kinds = _kinds(title)
    if own:
        kind = own[0]
    else:
        strong = [k for k in kinds if k != "view"]
        if not kinds:
            return None
        kind = strong[0] if len(strong) == 1 else "view"     # two different verbs, and it is not clear which is about this stock
    if kind == "upgrade" and TO_HOLD.search(title):
        kind = "target_raise"                           # up to "hold" only: a small plus, not a buy call
    return kind, (houses[0] if len(houses) == 1 else "several brokers" if houses else "a broker")


def broker_calls(items, stocks, old=()):
    """Calls from [(title, url, source, time)]. The same call told by several papers is kept once."""
    out, have = [], [(c["symbol"], c["kind"], c.get("house"), parse(c["time"])) for c in old if c["source"] == "broker"]
    terms = {s.symbol: s.terms for s in stocks}
    for title, url, paper, when in sorted((i for i in items if i[3]), key=lambda i: i[3]):
        if not (BROKER_WORDS.search(title) or any(rx.search(title) for _, rx in HOUSES)):
            continue
        sym = match_stock(title, stocks)
        hit = broker_kind(title, terms[sym]) if sym else None
        if not hit:
            continue
        kind, house = hit
        vague = ("a broker", "several brokers")
        if any(s == sym and k == kind and abs(when - t) < dt.timedelta(days=5) and (h == house or h in vague or house in vague)
               for s, k, h, t in have):
            continue
        have.append((sym, kind, house, when))
        out.append({"id": f"broker:{sym}:{kind}:{house}:{when.astimezone(IST):%Y%m%d}", "source": "broker", "kind": kind, "symbol": sym,
                    "time": stamp(when), "house": house, "text": title, "paper": paper, "url": url})
    return out


def read_headlines(days):
    out, failed = [], 0
    for q in QUERIES:
        try:
            out += nf.parse_feed(nf.http_get("https://news.google.com/rss/search?q=" + urllib.parse.quote_plus(f"{q} when:{days}d")
                                             + "&hl=en-IN&gl=IN&ceid=IN:en"), "Google News")
        except Exception:                               # noqa: BLE001
            failed += 1
        time.sleep(nf.GOOGLE_DELAY_SECONDS)
    if failed == len(QUERIES):
        raise RuntimeError("Google News did not answer")
    return out


# ------------------------------------------------------------------------------------------------
def collect(stocks, log=print):
    """Read all three sources and add what is new to calls.json. A source that fails is noted, not fatal."""
    stocks = [s for s in stocks if s.type == "stock"]
    symbols = {s.nse_symbol: s.symbol for s in stocks if s.nse_symbol}
    old = load(FILE, {})
    calls = {c["id"]: c for c in old.get("calls", [])}
    seen, t = set(old.get("seen", [])), now()
    days = 3 if calls else 10                           # the first run looks further back
    feeds, new = {}, []
    nse = Nse()

    def feed(name, label, fn):
        try:
            got, detail = fn()
            new.extend(got)
            feeds[name] = {"label": label, "ok": True, "time": stamp(), "detail": detail}
        except Exception as e:                          # noqa: BLE001 - the other sources still count
            feeds[name] = {**(old.get("feeds", {}).get(name) or {}), "label": label, "ok": False, "detail": str(e)[:150]}

    def insiders():
        got, n, failed = insider_calls(nse, symbols, t.date() - dt.timedelta(days=days + 2), seen)
        if failed:
            log(f"Calls: {failed} insider filing(s) could not be read; the next run tries again")
        return got, f"{n} filings read, {len(got)} market trades by insiders"

    def deals():
        got, n = [], 0
        for kind in ("bulk", "block"):
            rows = read_deals(nse, kind, t.date() - dt.timedelta(days=days + 2), t.date())
            n += len(rows)
            got += deal_calls(rows, symbols, kind)
        return got, f"{n} deals read, {len(got)} by funds"

    def brokers():
        items = read_headlines(days)
        got = broker_calls(items, stocks, calls.values())
        return got, f"{len(items)} headlines read, {len(got)} new broker calls"

    feed("insider", "Insider trades (NSE filings)", insiders)
    feed("fund", "Bulk and block deals (NSE)", deals)
    feed("broker", "Broker ratings (Google News)", brokers)
    for c in new:
        c["symbol"] = symbols.get(c["symbol"], c["symbol"])
        calls.setdefault(c["id"], {**c, "found": stamp()})
    cutoff = t - dt.timedelta(days=KEEP_DAYS)
    kept = sorted((c for c in calls.values() if parse(c["time"]) >= cutoff), key=lambda c: c["time"], reverse=True)
    save(FILE, {"updated": stamp(), "feeds": feeds, "calls": kept, "seen": sorted(seen, key=lambda x: (len(x), x))[-3000:]})
    log("Calls: " + "; ".join(f"{f['label']}: {f['detail'] if f['ok'] else 'FAILED ' + f['detail']}" for f in feeds.values()))
    return kept, feeds
