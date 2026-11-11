import json, pathlib, pandas as pd, numpy as np
from analysis.render_kit import detect_patterns, line_y
root=pathlib.Path(__file__).parent
result=[]
for item in json.loads((root/'manifest.json').read_text()):
 if 'file' not in item: continue
 raw=json.loads((root/item['file']).read_text())['data']
 df=pd.DataFrame({k:raw[k] for k in ('open','high','low','close')});df['volume']=raw['vol'];df['timestamp']=pd.to_datetime(raw['time'],unit='s',utc=True);df=df.tail(300).reset_index(drop=True)
 patterns=detect_patterns(df, log_axis=False,include_past_market=True)
 for pattern in patterns:
  entry={'symbol':item['symbol'],'tf':item['timeframe'],'type':pattern.get('type'),'law_slug':pattern.get('law_slug'),'lines':[]}
  for line in pattern.get('lines',[]):
   a=max(0,int(line.get('x0',0))); b=min(len(df)-1,int(line.get('x1',len(df)-1)))
   count=0
   for i in range(a,b+1):
    p=line_y(line,i); lo=min(df.open[i],df.close[i]);hi=max(df.open[i],df.close[i]); count+=int(lo < p < hi)
   entry['lines'].append({'side':line.get('side'),'start':a,'end':b,'body_intersections':count,'candles':max(0,b-a+1),'points':len(line.get('points') or [])})
  result.append(entry)
 print(item['symbol'],item['timeframe'],'patterns',len(patterns))
(root/'geometry.json').write_text(json.dumps(result,indent=2,default=str));print(json.dumps(result,indent=2,default=str))
