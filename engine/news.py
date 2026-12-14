"""Morning news: runs the news finder, saves news.json for the app and the Word report."""
import datetime as dt
import re

from . import news_finder as nf
from .config import DATA, REPORT_KEEP_DAYS, REPORTS, WATCHLIST_CSV
from .util import save, stamp, today


def _item(it, sym):
    return {"symbol": sym, "title": it.title, "url": it.url, "source": it.source,
            "time": it.published.isoformat() if it.published else None, "tags": it.tags,
            "mood": it.mood, "score": it.score, "filing": it.origin == "filing"}


def build_news():
    nf.REPORT_DIR = REPORTS
    out = nf.main(["--watchlist", str(WATCHLIST_CSV), "--sort", "importance"])
    ctx = nf.LAST_CTX or {}
    top = [_item(it, s.symbol) for it, s in ctx.get("top", [])]
    by = {}
    for s in ctx.get("stocks", []):
        if s.items:
            by[s.symbol] = [_item(it, s.symbol) for it in sorted(s.items, key=lambda i: -i.score)[:6]]
    save(DATA / "news.json", {"generated": stamp(), "report": f"reports/{out.name}", "top": top,
                              "by_symbol": by, "notes": list(nf.NOTES)[-8:]})
    cutoff = today() - dt.timedelta(days=REPORT_KEEP_DAYS)
    for f in REPORTS.glob("Stock_News_*"):
        m = re.search(r"(\d{4}-\d{2}-\d{2})", f.name)
        if m and dt.date.fromisoformat(m.group(1)) < cutoff:
            f.unlink()
    return out
