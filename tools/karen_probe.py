import http.cookiejar, urllib.request, urllib.parse, datetime as dt, json, re, gzip
from concurrent.futures import ThreadPoolExecutor
UA={"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36","Accept":"*/*","Accept-Language":"en-US,en;q=0.9"}
op=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
def raw(u,h={}):
    r=op.open(urllib.request.Request(u,headers={**UA,**h}),timeout=25); b=r.read()
    return (gzip.decompress(b) if b[:2]==b"\x1f\x8b" else b).decode("utf-8","replace")
def show(u,n=3000,h={}):
    try: t=raw(u,h); print("\n### OK",len(t),u); print(t[:n]); return t
    except Exception as e: print("\n### FAIL",u,repr(e)[:150]); return ""
A="https://nsearchives.nseindia.com/content/"
t=show(A+"RSS/Insider_Trading.xml",6000)
links=re.findall(r"<link>(https?://[^<]+\.xml)</link>",t)[:3]
for l in links: show(l,9000)
t=show(A+"RSS/Sast_Regulation29.xml",2500)
try: raw("https://www.nseindia.com/companies-listing/corporate-filings-insider-trading")
except Exception as e: print(e)
R={"Referer":"https://www.nseindia.com/companies-listing/corporate-filings-insider-trading"}
d=dt.date.today()
for q in ["index=equities","index=equities&from_date=01-12-2026&to_date=15-12-2026","index=equities&symbol=HFCL","index=equities&from_date=01-06-2026&to_date=30-06-2026","index=equities&from_date=01-06-2025&to_date=10-06-2025"]:
    show("https://www.nseindia.com/api/corporates-pit?"+q,900,R)
for a,b in (("01-12-2026","21-12-2026"),("01-06-2025","30-06-2025"),("21-12-2026","21-12-2026")):
  for o in ("bulk_deals","block_deals"):
    try:
        j=json.loads(raw(f"https://www.nseindia.com/api/historicalOR/bulk-block-short-deals?optionType={o}&from={a}&to={b}",R))["data"]
        print("\n### deals",o,a,b,len(j),sorted({x["BD_DT_DATE"] for x in j}), j[:1])
    except Exception as e: print("deals fail",o,a,repr(e)[:200])
print("\n### BULK"); print(raw(A+"equities/bulk.csv"))
G=['"target price" (buy OR upgrade OR downgrade) brokerage when:3d','upgrades to buy target price brokerage India when:3d','brokerage radar stocks Jefferies CLSA Nomura target when:3d','brokerage "initiates coverage" buy India when:3d','"raises target" buy brokerage NSE when:3d','Motilal Oswal OR "ICICI Securities" OR "Kotak Institutional" upgrades OR initiates when:3d','promoter acquires shares open market scanx when:3d']
def g(s):
    try: return s,re.findall(r"<title>(.*?)</title>",raw("https://news.google.com/rss/search?q="+urllib.parse.quote_plus(s)+"&hl=en-IN&gl=IN&ceid=IN:en"))[1:]
    except Exception as e: return s,[repr(e)]
for s,x in ThreadPoolExecutor(4).map(g,G): print("\n### NEWS",s,len(x)); print("\n".join(x[:70]))
