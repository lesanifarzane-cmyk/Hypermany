import json,pathlib,hashlib,pandas as pd, math
from analysis.render_kit import detect_patterns,line_y,_atr
root=pathlib.Path(__file__).parent; out=[]
for r in json.loads((root/'manifest.json').read_text()):
 if 'file' not in r:continue
 raw=(root/r['file']).read_bytes();assert hashlib.sha256(raw).hexdigest()==r['sha256'];data=json.loads(raw)
 if r['market']=='spot':
  df=pd.DataFrame([[x[0],x[1],x[2],x[3],x[4],x[5]] for x in data],columns=['timestamp','open','high','low','close','volume']);df['timestamp']=pd.to_datetime(df.timestamp,unit='ms',utc=True)
 else:
  x=data['data'];df=pd.DataFrame({k:x[k] for k in ('open','high','low','close')});df['timestamp']=pd.to_datetime(x['time'],unit='s',utc=True);df['volume']=x['vol']
 for k in ('open','high','low','close','volume'):df[k]=pd.to_numeric(df[k])
 df=df.tail(300).reset_index(drop=True); atr=float(_atr(df)); pats=detect_patterns(df,log_axis=False,include_past_market=True)
 record={'dataset':r['file'],'sha256':r['sha256'],'patterns':[]}
 for p in pats:
  item={'type':p.get('type'),'lines':[]}
  for l in p.get('lines') or []:
   start=max(0,int(l.get('x0',0)));end=min(len(df)-1,int(l.get('x1',len(df)-1))); collisions=[]
   for i in range(start,end+1):
    y=float(line_y(l,i))
    if min(df.open[i],df.close[i]) < y < max(df.open[i],df.close[i]):collisions.append(i)
   pts=l.get('points') or []
   item['lines'].append({'side':l.get('side'),'x0':start,'x1':end,'slope':l.get('slope'),'anchor_count':len(pts),'body_cross_indices':collisions})
  record['patterns'].append(item)
 out.append(record); print(r['market'],r['symbol'],r['timeframe'],[(p['type'],len(p['lines']),sum(len(x['body_cross_indices']) for x in p['lines'])) for p in record['patterns']])
(root/'geometry_metrics.json').write_text(json.dumps(out,indent=2,default=str))
