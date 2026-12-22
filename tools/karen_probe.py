import http.cookiejar, urllib.request, urllib.error, datetime as dt, json
UA={"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36","Accept":"*/*","Accept-Language":"en-US,en;q=0.9"}
op=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
def get(u,h={},n=1500):
    try:
        r=op.open(urllib.request.Request(u,headers={**UA,**h}),timeout=25); b=r.read()
        if b[:2]==b"\x1f\x8b":
            import gzip; b=gzip.decompress(b)
        print("\n###",r.status,len(b),r.headers.get("content-type"),u); print(b[:n].decode("utf-8","replace")); return b
    except Exception as e:
        print("\n### FAIL",u,repr(e)[:200])
d=dt.date.today(); f=d-dt.timedelta(days=7)
A="https://nsearchives.nseindia.com/content/"
for u in ["equities/bulk.csv","equities/block.csv","RSS/Insider_Trading.xml","RSS/Online_announcements.xml","RSS/Sast_Regulation29.xml","RSS/Sast_Regulation7.xml","RSS/PIT.xml"]: get(A+u)
get("https://www.nseindia.com/",n=100); get("https://www.nseindia.com/companies-listing/corporate-filings-insider-trading",n=100)
R={"Referer":"https://www.nseindia.com/companies-listing/corporate-filings-insider-trading"}
q=f"from_date={f:%d-%m-%Y}&to_date={d:%d-%m-%Y}"
get("https://www.nseindia.com/api/corporates-pit?index=equities&"+q,R)
get("https://www.nseindia.com/api/historicalOR/bulk-block-short-deals?optionType=bulk_deals&from=%s&to=%s"%(f.strftime("%d-%m-%Y"),d.strftime("%d-%m-%Y")),R)
B={"Referer":"https://www.bseindia.com/","Origin":"https://www.bseindia.com"}
get("https://www.bseindia.com/",n=100)
for u in [f"https://api.bseindia.com/BseIndiaAPI/api/InsiderTrade15/w?fromdt={f:%Y%m%d}&todt={d:%Y%m%d}&scripcode=",
 f"https://api.bseindia.com/BseIndiaAPI/api/Cinsidertrading/w?fromdt={f:%Y%m%d}&todt={d:%Y%m%d}&scripcode=",
 f"https://api.bseindia.com/BseIndiaAPI/api/AnnSubCategoryGetData/w?pageno=1&strCat=Insider+Trading+%2F+SAST&strPrevDate={f:%Y%m%d}&strScrip=&strSearch=P&strToDate={d:%Y%m%d}&strType=C&subcategory=-1",
 f"https://api.bseindia.com/BseIndiaAPI/api/BulkBlockDeal/w?flag=1&fromdt={f:%Y%m%d}&todt={d:%Y%m%d}&scripcode="]: get(u,B)
get("https://www.bseindia.com/markets/equity/EQReports/bulk_deals.aspx",B)
get("https://www.bseindia.com/corporates/Insider_Trading_new.aspx",B)
for u in ["https://trendlyne.com/portfolio/bulk-block-deals/insider-trading-sast/all/","https://www.screener.in/trades/","https://openinsider.in/","https://www.moneycontrol.com/stocks/marketstats/bulk-deals/nse/","https://www.moneycontrol.com/rss/brokeragerecos.xml","https://www.moneycontrol.com/rss/buzzingstocks.xml","https://economictimes.indiatimes.com/markets/stocks/recos/rssfeeds/3053611.cms"]: get(u,n=700)
import urllib.parse
for s in ['"target price" (buy OR upgrade OR downgrade) brokerage stock when:2d','(promoter OR promoters) (buys OR bought OR acquires) shares "open market" when:7d','(upgrades OR upgraded OR initiates) (Jefferies OR CLSA OR "Morgan Stanley" OR Nomura OR UBS OR Citi) India stock when:7d','"bulk deal" buys stake when:3d']:
    b=get("https://news.google.com/rss/search?q="+urllib.parse.quote_plus(s)+"&hl=en-IN&gl=IN&ceid=IN:en",n=0)
    if b:
        import re; print("\n".join(re.findall(r"<title>(.*?)</title>",b.decode())[:45]))
