import re, json, urllib.request, http.cookiejar, gzip, collections
from concurrent.futures import ThreadPoolExecutor
UA={"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36","Accept":"*/*","Accept-Language":"en-US,en;q=0.9"}
op=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
def raw(u,h={}):
    r=op.open(urllib.request.Request(u,headers={**UA,**h}),timeout=40); b=r.read()
    return (gzip.decompress(b) if b[:2]==b"\x1f\x8b" else b).decode("utf-8","replace")
P="https://www.nseindia.com/companies-listing/corporate-filings-insider-trading"
R={"Referer":P}
N="https://www.nseindia.com/api/"
def g(u,n=1500):
    try: x=raw(u,R); print("\nOK",len(x),u,"\n",x[:n]); return json.loads(x)
    except Exception as e: print("\nFAIL",u,repr(e)[:100])
# no cookies first: does it work without the page visit?
a=g(N+"corporates-pit-gg?index=equities",3500)
raw(P)
js=raw("https://www.nseindia.com/dist/js/sections/corporate-filings.js?v=04122026")
for m in re.finditer(r"corporates-pit-gg",js): print("JS",js[max(0,m.start()-250):m.end()+500].replace("\n"," ")); 
for q in ["index=equities&from_date=01-12-2026&to_date=21-12-2026","index=equities&from_date=01-06-2026&to_date=30-06-2026","index=equities&symbol=CHAMBLFERT"]:
    b=g(N+"corporates-pit-gg?"+q,300)
    d=(b or {}).get("data") if isinstance(b,dict) else b
    if d:
        print(len(d),"rows; keys",list(d[0])); print(json.dumps(d[:3])[:3000])
        for k,v in d[0].items():
            if isinstance(v,str) and len({x.get(k) for x in d})<40: print(k,collections.Counter(x.get(k) for x in d).most_common(14))
