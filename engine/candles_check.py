"""Second look for engine/candles_bt.py: patterns against stocks that pass the SAME filter, and TA-Lib's own pattern
definitions as a cross-check.   pip install TA-Lib; python -m engine.candles_check candles.json.gz
"""
import sys
import numpy as np,talib,gzip,json
from . import candles_bt as B
from .candles import BEAR, BULL
B.load_all(sys.argv[1])
G=B.G;M=G['M'];K,T=G['ok'].shape
N=talib.get_function_groups()['Pattern Recognition']
Q={}
for n in N:Q[n,1]=np.zeros((K,T),bool);Q[n,-1]=np.zeros((K,T),bool)
for a in range(K):
    i=np.where(M['h'][a]>M['l'][a])[0]
    x=[M[k][a,i].copy() for k in 'ohlc']
    for n in N:
        r=getattr(talib,n)(*x)
        Q[n,1][a,i]=r>0;Q[n,-1][a,i]=r<0

base={}
def rel(f):
    F=G['F'][f];out={}
    for h in B.H:
        r,x=G['ex'][h];y=np.full(r.shape,np.nan)
        for q in range(5):
            m=F&(G['fifth']==q)&~np.isnan(r);n=m.sum(0)
            mean=np.where(n>4,np.where(m,r,0).sum(0)/np.maximum(n,1),np.nan)
            y=np.where(m,r-mean,y)
        out[h]=(r,y)
    return out
save=G['ex']
print('filter alone, vs look-alikes',{(f,p):[B.line(G['F'][f],p)[h][:2] for h in(10,20)] for f in B.FILTERS for p in B.PERIODS})
allc={('mine',n):G['P'][n] for n in BULL};allc.update({('talib',n):m for (n,s),m in Q.items() if s==1})
c={}
for f in B.FILTERS:
    G['ex']=rel(f)
    for (src,n),m in allc.items():
        L={p:B.line(m&G['F'][f],p) for p in B.PERIODS}
        for h in(5,10,20):
            if h not in L['2010-17'] or L['2010-17'][h][3]<100:continue
            y=[L[p].get(h) for p in L];k=c.setdefault(src,[0,0,0]);k[0]+=1
            if y[0][0]>.24 and y[0][1]>=2.5:
                ok=all(z and z[0]>.24 and z[1]>=1.65 for z in y[1:]);k[1]+=1;k[2]+=ok
                print(src,n,f,h,[[round(float(v),2) for v in z] for z in y],'CONFIRMED' if ok else '')
            if (n=='inverted hammer' or n=='CDLMATCHINGLOW') and f=='strong + trending':print('   ',src,n,h,[[round(float(v),2) for v in z] for z in y])
print('tried, picked, confirmed',c)
