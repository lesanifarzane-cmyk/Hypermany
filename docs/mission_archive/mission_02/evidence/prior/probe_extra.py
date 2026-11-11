import json,math,sys,numpy as np,pandas as pd
from analysis.viva_geometry import log_ohlc,fit_patterns
from analysis.pattern_law import pair_metrics,classify_pair
from analysis.patterns16 import detect_pivot_patterns
records=[]
def run(n,i,e,f,check=lambda a,b:a==b):
 try:
  a=f();r='PASS' if check(a,e) else 'FAIL';records.append(dict(name=n,input=i,expected=e,actual=a,result=r,reason='' if r=='PASS' else 'Expected behavior differs from observed.'))
 except Exception as x: records.append(dict(name=n,input=i,expected=e,actual=type(x).__name__+': '+str(x),result='ERROR',reason='Probe raised.'))
def invalid(v):
 try:log_ohlc(pd.DataFrame([dict(open=1,high=v,low=1,close=1)]));return 'accepted'
 except ValueError:return 'rejected'
for v in [0,-1,float('nan'),float('inf')]:run('log_ohlc input '+str(v),'one OHLC bar','rejected',lambda v=v:invalid(v))
# Raw line dictionaries, fixed geometry; held data frame length changes and shift is explicit.
def line_window(k):
 u={'slope':-.3,'intercept':160.+.3*k,'x0':0,'x1':149-k};l={'slope':-.1,'intercept':100.+.1*k,'x0':0,'x1':149-k};m=pair_metrics(u,l,149-k);return classify_pair(m,{})
run('window shifts with same fitted line','150 bars vs tail 120; adjusted intercepts','WEDGE_FALLING',lambda:line_window(30));run('window shift original','full 150 bars','WEDGE_FALLING',lambda:line_window(0))
# independent hypothetical OHLC; not market data
n=180;x=np.arange(n);mid=100-0.05*x;osc=4*np.sin(x*2*np.pi/24);close=mid+osc;df=pd.DataFrame({'timestamp':pd.date_range('2026-01-01',periods=n,freq='4h'),'open':close,'close':close,'high':close+.3,'low':close-.3,'volume':1.})
def runfit(k):
 a=fit_patterns(df,lookback=k,robust=True);return [{'slug':z.slug,'start':z.x0,'end':z.x1} for z in a[:3]]
try:
 full=runfit(180);short=runfit(120);records.append(dict(name='detector re-window empirical',input='synthetic oscillating declining tape, n180 vs lookback120',expected='inspect same structure/anchors',actual={'full':full,'tail':short},result='OBSERVED',reason='Different analysis window is not a viewport-only change; no automatically equivalent result asserted.'))
except Exception as e:records.append(dict(name='detector re-window empirical',input='synthetic oscillating declining tape',expected='return candidates',actual=repr(e),result='ERROR',reason='Probe error'))
print(json.dumps(records,indent=2,default=str));print('SUMMARY',len(records),file=sys.stderr)
