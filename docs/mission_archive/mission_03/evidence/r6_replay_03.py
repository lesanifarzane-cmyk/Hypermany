"""Mission 03: R6 archived corrected PEPE spot CSV; no Golden/Live claim."""
import json,hashlib,pathlib,pandas as pd
from analysis.engine_spot import best_pattern
from analysis.render_kit import detect_patterns
p=pathlib.Path('/tmp/viva_mission03_20261111/input/R6_ms_us_normalized.csv');df=pd.read_csv(p);df['timestamp']=pd.to_datetime(df.timestamp,utc=True);out=[]
for n in (100,150,179):
 d=df.tail(n).reset_index(drop=True); row={'window':n,'start':str(d.timestamp.iloc[0]),'end':str(d.timestamp.iloc[-1]),'rows':len(d),'source_sha256':hashlib.sha256(p.read_bytes()).hexdigest(),'scope':'closed candles; no exact live snapshot, market chart viewport or golden acceptance'}
 try:
  result=best_pattern(d,'1w',lookback=n);row['spot']=None if result is None else {'slug':result.slug,'start':result.x0,'end':result.x1,'upper_touches':list(result.upper.touches),'lower_touches':list(result.lower.touches)}
 except Exception as exc:row['spot_error']=repr(exc)
 try:
  a=detect_patterns(d,'LONG',log_axis=True);row['render_detector']=[{'type':x.get('type'),'edges':len(x.get('lines') or []),'points':[y.get('points',[]) for y in x.get('lines',[])]} for x in a]
 except Exception as exc:row['render_error']=repr(exc)
 out.append(row)
print(json.dumps(out,indent=2,default=str))
