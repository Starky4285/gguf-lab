"""Downloads daily candles since 2009 (watchlist, saved NIFTY 500 list, NIFTY 50) for engine/candles_bt.py.

    python -m engine.candles_data candles.json.gz

Read-only: it does not touch the bots or their accounts.
"""
import sys,gzip,json,time,random
import urllib.request,urllib.parse,datetime as dt
from concurrent.futures import ThreadPoolExecutor
from . import news_finder as nf
from .config import DATA, IST, WATCHLIST_CSV
n5=json.load(open(DATA/'universe.json'))['stocks']
wl=[s for s in nf.load_watchlist(WATCHLIST_CSV,set(),include_inactive=False) if s.type=='stock']
tick={s.yahoo:s.symbol for s in wl}
tick.update({r['symbol']+'.NS':r['symbol'] for r in n5 if r['symbol'] not in tick.values()})
def one(t):
    for a in range(5):
        try:
            u=f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(t,safe='')}?period1=1230768000&period2={int(time.time())}&interval=1d"
            r=json.load(urllib.request.urlopen(urllib.request.Request(u,headers={'User-Agent':'Mozilla/5.0'}),timeout=30))['chart']['result'][0]
            q=r['indicators']['quote'][0];out=[]
            for i,ts in enumerate(r.get('timestamp') or []):
                o,h,l,c,v=(q[k][i] for k in('open','high','low','close','volume'))
                if None in(o,h,l,c):continue
                b=[dt.datetime.fromtimestamp(ts,IST).date().isoformat(),round(o,3),round(h,3),round(l,3),round(c,3),int(v or 0)]
                if out and out[-1][0]==b[0]:out[-1]=b
                else:out.append(b)
            return t,out
        except Exception as e:
            err=e;time.sleep(2*(a+1)+random.random())
    return t,str(err)
t0=time.time();data={};bad={}
with ThreadPoolExecutor(8) as ex:
    for t,b in ex.map(one,['^NSEI']+list(tick)):
        if isinstance(b,str):bad[t]=b
        elif len(b)>=260:data[t]=b
doc={'nifty':data.pop('^NSEI'),'bars':{tick[t]:b for t,b in data.items()},'watchlist':sorted(s.symbol for s in wl),'sector':{r['symbol']:r.get('industry') for r in n5},'missing':bad}
gzip.open(sys.argv[1],'wt',compresslevel=3).write(json.dumps(doc,separators=(',',':')))
print(len(doc['bars']),len(tick),bad,doc['nifty'][0],doc['nifty'][-1],sum(map(len,doc['bars'].values())),time.time()-t0)
