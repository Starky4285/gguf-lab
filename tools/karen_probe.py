import re
from concurrent.futures import ThreadPoolExecutor
import urllib.request, urllib.parse, http.cookiejar, gzip
UA={"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36","Accept":"*/*","Accept-Language":"en-US,en;q=0.9"}
op=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
def raw(u,h={}):
    r=op.open(urllib.request.Request(u,headers={**UA,**h}),timeout=25); b=r.read()
    return (gzip.decompress(b) if b[:2]==b"\x1f\x8b" else b).decode("utf-8","replace")
P="https://www.nseindia.com/companies-listing/corporate-filings-insider-trading"
t=raw(P); 
js=[urllib.parse.urljoin(P,x) for x in re.findall(r'src="([^"]+\.js[^"]*)"',t)]
print(len(js))
def f(u):
    try: return u,raw(u)
    except Exception as e: return u,""
pat=re.compile(r"[\"'`/][A-Za-z0-9_/\-?=&.]*(?:pit|insider|sdd)[A-Za-z0-9_/\-?=&.]*",re.I)
print("PAGE",sorted(set(pat.findall(t)))[:60])
for u,b in ThreadPoolExecutor(6).map(f,js):
    m=sorted({x for x in pat.findall(b) if len(x)>6 and 'capit' not in x.lower()})
    if m: print(u,len(b),m[:40])
R={"Referer":P}
for u in ["https://www.nseindia.com/api/corporates-pit-gt?index=equities","https://www.nseindia.com/api/corporates-pit-revised?index=equities","https://www.nseindia.com/api/corporates-pit?index=equities&from_date=01-05-2026&to_date=10-05-2026","https://www.nseindia.com/api/corporate-sast-reg29?index=equities","https://www.nseindia.com/api/historicalOR/bulk-block-short-deals?optionType=bulk_deals&from=21-12-2026&to=21-12-2026&csv=true","https://www.nseindia.com/api/historicalOR/bulk-block-short-deals?optionType=block_deals&from=01-10-2025&to=31-12-2025&csv=true"]:
    try: x=raw(u,R); print("OK",len(x),x.count("\n"),u,x[:700])
    except Exception as e: print("FAIL",u,repr(e)[:100])
