"""Live check of engine/calls.py against the real sources. Saves nothing outside the job."""
import sys, json, collections; sys.path.insert(0, ".")
from engine import calls as C
from engine.run import load_watchlist
from engine.universe import extra_stocks
from engine import news_finder as nf
w = load_watchlist(); st = w + extra_stocks(w)
real = nf.http_get; shown = []
def spy(url, *a, **k):
    b = real(url, *a, **k)
    if "WebXMLFile" in url and len(shown) < 1:
        shown.append(1); print("XBRL SAMPLE", b.decode("utf-8", "replace")[:9000])
    return b
nf.http_get = spy
kept, feeds = C.collect(st)
print(json.dumps(feeds, indent=1)); print(collections.Counter(c["kind"] for c in kept))
for c in kept: print(c["time"][:16], c["kind"], c["symbol"], c.get("house") or c.get("value"), "|", c["text"][:170])
