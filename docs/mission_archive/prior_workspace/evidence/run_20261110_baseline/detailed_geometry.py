import json, pathlib, hashlib, math, pandas as pd, numpy as np
from analysis.render_kit import detect_patterns,line_y,_atr
from analysis.pattern_law import pair_metrics, classify_pair
root=pathlib.Path(__file__).parent; result=[]
for record in json.loads((root/'manifest.json').read_text()):
 p=root/record['file']; assert hashlib.sha256(p.read_bytes()).hexdigest()==record['sha256']
 raw=json.loads(p.read_text())['data'];df=pd.DataFrame({k:raw[k] for k in ('open','high','low','close')});df['volume']=raw['vol'];df['timestamp']=pd.to_datetime(raw['time'],unit='s',utc=True);df=df.tail(300).reset_index(drop=True); atr=float(_atr(df));patterns=detect_patterns(df,log_axis=False,include_past_market=True)
 for ptn in patterns:
  entry={'dataset':record['file'],'source_sha256':record['sha256'],'type':ptn.get('type'),'atr':atr,'lines':[]}
  lines=ptn.get('lines') or []
  if len(lines)==2:
   try:
    m=pair_metrics(lines[0],lines[1],len(df)-1,df=df); entry['law_classification']=classify_pair(m,{});entry['pair_metrics']={k:v for k,v in m.items() if k in ('conv_rel','conv_abs','delta','same_sign','rel_u','rel_l')}
   except Exception as e:entry['law_error']=type(e).__name__
  for ln in lines:
   side=ln.get('side');col='high' if side=='HIGH' else 'low'; pts=[]
   for pt in ln.get('points') or []:
    try:
     ts=pd.Timestamp(pt.get('ts') or pt.get('timestamp')); idxs=np.flatnonzero(df.timestamp==ts); idx=int(idxs[0]); px=float(pt['price']); diff=abs(float(line_y(ln,idx))-px); local=(2<=idx<len(df)-2 and (df[col].iloc[idx]>=df[col].iloc[idx-2:idx+3].max() if side=='HIGH' else df[col].iloc[idx]<=df[col].iloc[idx-2:idx+3].min())); pts.append({'index':idx,'timestamp':str(ts),'price':px,'matches_wick':math.isclose(px,float(df[col].iloc[idx]),rel_tol=1e-9,abs_tol=1e-9),'line_delta_atr':round(diff/atr,5) if atr else None,'confirmed_fractal_2_2':bool(local)})
    except Exception as e:pts.append({'error':type(e).__name__})
   a=max(0,int(ln.get('x0',0)));b=min(len(df)-1,int(ln.get('x1',len(df)-1))); last=max([p['index'] for p in pts if 'index' in p],default=a)
   def crosses(i):
    y=float(line_y(ln,i));return min(df.open.iloc[i],df.close.iloc[i])<y<max(df.open.iloc[i],df.close.iloc[i])
   entry['lines'].append({'side':side,'x0':a,'x1':b,'last_pivot':last,'break_x':ln.get('break_x'),'slope':ln.get('slope'),'points':pts,'touches_within_0_1_atr':sum(1 for p in pts if p.get('line_delta_atr') is not None and p['line_delta_atr']<=.1),'body_crossings_to_last_anchor':[i for i in range(a,min(last,b)+1) if crosses(i)],'body_crossings_after_last_anchor':[i for i in range(max(a,last+1),b+1) if crosses(i)]})
  result.append(entry)
(root/'detailed_geometry_after.json').write_text(json.dumps(result,indent=2,default=str));
for r in result:
 if r['type'] in ('FLAG_BULL','FLAG_BEAR','PENNANT_BULL','PENNANT_BEAR'):
  print(r['dataset'],r['type'],'law',r.get('law_classification'),'metrics',r.get('pair_metrics'))
  for l in r['lines']: print(' ',l['side'],'slope',l['slope'],'anchors',[(p.get('index'),p.get('matches_wick'),p.get('line_delta_atr'),p.get('confirmed_fractal_2_2')) for p in l['points']],'touches_at_0.1atr',l['touches_within_0_1_atr'],'body-before',l['body_crossings_to_last_anchor'],'body-after',l['body_crossings_after_last_anchor'],'break',l['break_x'])
