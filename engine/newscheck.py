"""News check for the bots (Jarvis and Ultron): looks for red-flag headlines about a company.

A headline only counts if it names the company and is not a market round-up. Two kinds of flags:
  serious    - fraud or probes, regulator bans/curbs/USFDA action, default/insolvency, auditor quitting,
               credit downgrades, pledge invoked. Blocks a buy (news from the last 7 days)
               and sells a holding when it appears after the bot bought.
  block-only - CEO/top-boss exits, plant accidents, regulator penalties/notices, weak results, broker
               downgrades, promoter selling, surveillance. Blocks a buy
               (news from the last 3 days) but does not force a sale.
Cost cutting, layoffs and city exits are deliberately NOT flags: for loss-makers they are often good
news (Swiggy, Dec 2026).
"""
import datetime as dt
import re

from . import news_finder as nf
from .util import now

SERIOUS_HOURS = 7 * 24
BLOCK_HOURS = 72

_FLAGS = [
    # (name, serious, pattern)
    ("Fraud or probe", True,
     r"\b(forensic audit|money laundering|siphon\w*|embezzl\w*|whistle-?blower|insider trading|fraudulent"
     r"|accounting\s+(fraud|irregularit\w*)|financial irregularit\w*"
     r"|(promoters?|founders?|directors?|chairman|md|ceo)\s+(\w+\s+){0,3}(arrested|booked|detained)"
     r"|(ed|cbi|sfio|dri|income[- ]tax|i-t|it department|enforcement directorate|gst)\s+(raids?|searches|probe|summons|case|notice)"
     r"|raid(s|ed)?\s+(on|at)|under\s+(the\s+)?(probe|investigation|scanner|lens)|probe\s+(into|against|ordered))\b"),
    ("Regulator action", True,
     r"\b(sebi|rbi|nse|bse|mca|usfda|fda|cci|irdai|dgca|cdsco)\b.{0,50}\b(bans?|bars?|barred|debar\w*"
     r"|interim order|restrain\w*|curbs?|restrict\w*|suspend\w*|warning letter|import alert|form 483"
     r"|observations?)\b|\b(warning letter|import alert|form 483)\b|\blicen[cs]e\s+(cancel\w*|suspend\w*|revok\w*)\b"
     r"|\b(observations?|bans?)\b.{0,30}\b(from|by)\s+(the\s+)?(sebi|rbi|usfda|fda|cci|nse|bse)\b"),
    ("Default or insolvency", True,
     r"\b(default(s|ed)?\s+on|defaults\b|insolvency|bankrupt\w*|nclt\s+admits|admitted\s+(to|under|into)\s+(nclt|ibc|insolvency)"
     r"|cirp|ibc|missed\s+(\w+\s+){0,2}(payment|repayment|redemption)s?|wilful defaulter|debt restructuring)\b"),
    ("Pledge invoked", True, r"\b(invok\w*\s+(\w+\s+){0,3}pledge\w*|pledge\w*\s+(\w+\s+){0,3}invok\w*)\b"),
    ("Auditor quits", True,
     r"\bauditors?\s+(resign\w*|quits?|exit\w*|steps?\s+down)\b|\b(resign\w*|quits?)\b.{0,30}\bas\s+(statutory\s+)?auditors?\b"),
    ("Credit rating downgrade", True,
     r"\b(crisil|icra|care ratings?|careedge|india ratings|ind-ra|fitch|moody'?s|s&p|acuite|brickwork)\b.{0,50}"
     r"\b(downgrade\w*|cuts?|lowers?|lowered|negative watch|outlook to negative)\b|\b(credit\s+)?rating\s+(downgraded|cut|lowered)\b"),
    ("Accident or plant shutdown", False,
     r"\b(fire|explosion|blast|gas leak|accident|mishap)\b.{0,60}\b(plant|factory|unit|facility|refinery|mine|warehouse)\b"
     r"|\b(plant|factory|facility|refinery)\b.{0,30}\b(fire|explosion|blast|shut\s*down|shut|halted|suspended)\b"
     r"|\b(halts?|suspends?)\s+(production|manufacturing)\b"),
    ("Fraud allegation", False, r"\b(fraud|scam)s?\b"),
    ("Regulator penalty or notice", False,
     r"\b(sebi|rbi|nse|bse|mca|usfda|fda|cci|irdai)\b.{0,50}\b(penalt(y|ies)|fines?|fined|show[- ]cause)\b"
     r"|\b(penalt(y|ies)|fines?|show[- ]cause notice)\b.{0,30}\b(from|by)\s+(the\s+)?(sebi|rbi|usfda|fda|cci|nse|bse)\b"),
    ("CEO or top boss exit", False,
     r"\b(ceo|cfo|md|managing director|chairman|chairperson|whole[- ]time director)s?\b.{0,40}\b(resign\w*|quits?|steps?\s+down|sacked|removed|arrested)\b"
     r"|\b(resign\w*|quits?|steps?\s+down)\b.{0,30}\b(ceo|cfo|managing director|chairman)\b"),
    ("Weak results", False,
     r"\b(net\s+)?loss\s+(widens|widened|widening|deepens|deepened)\b"
     r"|\bprofit\s+(falls?|fell|drops?|dropped|plunges?|plunged|slumps?|slumped|declines?|declined|sinks?|sank|tumbles?"
     r"|tumbled|slides?|slid|halves|halved|dips?|dipped|down\s+\d)"
     r"|\b(revenue|sales)\s+(falls?|fell|drops?|dropped|declines?|declined|slumps?|slumped|plunges?|plunged)\b"
     r"|\bmiss(es|ed)?\s+(estimates|expectations|street)\b|\b(weak|poor|disappointing|dismal|tepid)\s+(q[1-4]|quarter|results"
     r"|earnings|numbers|show|performance)\b|\b(cuts?|lowers?|slashes)\s+(\w+\s+)?(guidance|outlook|forecast)\b|\bswings?\s+to\s+(a\s+)?loss\b"),
    ("Broker downgrade", False,
     r"\bdowngrade[sd]?\b.{0,30}\b(sell|reduce|underperform|underweight|neutral|hold|equal[- ]weight)\b"
     r"|\b(cuts?|lowers?|slashes|trims?)\s+(its\s+|the\s+)?(target|tp|price target)\b|\btarget\s+(price\s+)?(cut|lowered|slashed|trimmed)\b"
     r"|\b(sell|reduce|underperform|underweight)\s+(rating|call|recommendation)\b"),
    ("Promoter selling or pledging", False,
     r"\bpromoters?\b.{0,40}\b(sells?|sold|selling|offload\w*|dilut\w*|trims?|pares?|cuts? stake|reduces? stake|pledge[sd]?|pledging)\b"
     r"|\bpledged shares\b|\bpledge[sd]?\s+(shares|stake)\b|\boffer for sale\b|\bofs\b"),
    ("Surveillance or lower circuit", False,
     r"\b(asm|gsm)\b|\b(additional|graded|enhanced)\s+surveillance\b|\btrade[- ]to[- ]trade\b|\blower circuit\b"),
]
FLAGS = [(name, serious, re.compile(p, re.I)) for name, serious, p in _FLAGS]

# Headlines that look alarming but are good or neutral news
BENIGN = re.compile(
    r"\bcyber\s*(fraud|crime|scam)\w*|\bfraudsters?\b|\bduped\b|\bcheated\b|\blos(es|t)\s+(rs|₹)|\bvictims?\b|\bimpersonat\w*"
    r"|\bphishing\b|\bdigital arrest\b|\bfake\s+(calls?|messages?|websites?|apps?|accounts?)\b|\bsenior citizens?\b"
    r"|\bcustomers?'?s?\b.{0,25}\b(accounts?|money|funds|deposits?)\b|\baccount\s*holders?\b|\bdepositors?\b"
    r"|\bfrom\s+(\S+\s+){0,4}accounts?\b|\b(declares?|declared|classif\w*|reports?)\s+(\S+\s+){0,6}(as\s+)?fraud\b"
    r"|\b(zero|nil|no)\s+(observations?|483|warning)\b|\bclean chit\b|\bno\s+(penalty|fine|action)\b"
    r"|\b(waive[sd]?|quash\w*|set aside|acquit\w*)\b|\bdismiss\w*\s+.{0,20}(case|plea|petition|appeal|suit)\b"
    r"|\b(lifts?|revokes?|removes?|withdraws?|ends?)\s+.{0,20}(ban|curbs?|restrictions?|penalty|order|surveillance|asm|gsm)\b"
    r"|\bpledge\s+(released|revoked)\b|\breleases?\s+(of\s+)?pledge\b|\bloss\s+(narrow\w*|shrink\w*)\b|\bnarrower loss\b"
    r"|\bbeats?\s+(estimates|expectations|street)\b|\bupgrade[sd]?\b|\bexits? (asm|gsm)\b|\bout of (asm|gsm)\b",
    re.I)


TICKER = re.compile(r"\((nse|bse)\s*:\s*[^)]*\)", re.I)


def classify(title: str):
    """(flag name, serious) for a red-flag headline, else None."""
    title = TICKER.sub(" ", title or "")             # "(NSE:PNB)" is a ticker, not the exchange acting
    if not title.strip() or BENIGN.search(title):
        return None
    for name, serious, rx in FLAGS:
        if rx.search(title):
            return name, serious
    return None


def check(stock, when: dt.datetime = None, only_before: dt.datetime = None):
    """Red flags for one stock from Google News. Returns a list (newest first), or None if the
    search failed. `only_before` ignores headlines published after that time (no hindsight)."""
    if stock.type != "stock" or not stock.search:
        return []
    when = when or now()
    try:
        items = nf.google_news(stock, SERIOUS_HOURS)
    except Exception:                                   # noqa: BLE001 - network: the caller decides
        return None
    out, seen = [], set()
    for it in items:
        title = nf.clean(it.title)
        if not title or nf.ROUNDUP.search(title) or not nf.mentions(title, stock.terms):
            continue
        published = it.published or when
        if only_before and published > only_before:
            continue
        hit = classify(title)
        if not hit:
            continue
        name, serious = hit
        age_h = (when - published).total_seconds() / 3600
        if age_h > (SERIOUS_HOURS if serious else BLOCK_HOURS):
            continue
        key = nf.norm_key(title)[:80]
        if key in seen:
            continue
        seen.add(key)
        out.append({"symbol": stock.symbol, "flag": name, "serious": serious, "title": title, "url": it.url,
                    "source": it.source, "time": published.isoformat(timespec="seconds")})
    out.sort(key=lambda f: f["time"], reverse=True)
    return out
