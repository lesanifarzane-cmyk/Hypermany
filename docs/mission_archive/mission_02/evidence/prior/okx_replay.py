import json,hashlib,pathlib,pandas as pd
from analysis.viva_geometry import fit_patterns,detect_pivot_patterns
from analysis.engine_spot import best_pattern
root=pathlib.Path('/home/user/work/viva-audit/deep_audit_01');names=['okx_BTCUSDT_1Wutc_candidate.json','okx_BTCUSDT_1Wutc_older.json'];arr=[]
for f in names:arr+=json.loads((root/f).read_text())['data']
df=pd.DataFrame(arr,columns=['ts','open','high','low','close','volume','volCcy','volQuote','confirm']);df=df.drop_duplicates('ts').sort_values('ts').reset_index(drop=True);df['timestamp']=pd.to_datetime(df['ts'].astype('int64'),unit='ms',utc=True)
for c in ['open','high','low','close','volume']:df[c]=df[c].astype(float)
# Exclude 2026-10-05 forming weekly bar at Oct 10 publication; use only previous closed weekly candles.
df=df[df.timestamp < pd.Timestamp('2026-10-05T00:00:00Z')].reset_index(drop=True)
report={'purpose':'closed-candle baseline only: not visual or golden parity, excludes the partially formed publication-week candle','source':'OKX BTC-USDT spot, 1Wutc, public historical candles','utc_start':str(df.timestamp.iloc[0]),'utc_end':str(df.timestamp.iloc[-1]),'rows':len(df),'raw_files':{f:hashlib.sha256((root/f).read_bytes()).hexdigest() for f in names},'runs':{}}
def summary(p):
 if not p:return None
 return {'slug':p.slug,'x0':p.x0,'x1':p.x1,'upper_indices':list(p.upper.touches),'lower_indices':list(p.lower.touches),'score':p.score}
for lookback in (100,150,200):
 try:
  r=fit_patterns(df,lookback=lookback,robust=True);p=detect_pivot_patterns(df,lookback=lookback);best=best_pattern(df,'1w',lookback=lookback);report['runs'][str(lookback)]={'two_edge':[summary(x) for x in r],'pivot':[summary(x) for x in p],'best':summary(best)}
 except Exception as e:report['runs'][str(lookback)]={'error':repr(e)}
print(json.dumps(report,ensure_ascii=False,indent=2,default=str))
