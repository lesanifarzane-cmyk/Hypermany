import json,pathlib,hashlib,pandas as pd
from analysis import engine_spot,engine_perp
root=pathlib.Path(__file__).parent;out=[]
for r in json.loads((root/'manifest.json').read_text()):
 if 'file' not in r:continue
 raw=(root/r['file']).read_bytes();assert hashlib.sha256(raw).hexdigest()==r['sha256'];data=json.loads(raw)
 if r['market']=='spot':
  df=pd.DataFrame([[x[0],x[1],x[2],x[3],x[4],x[5]] for x in data],columns=['timestamp','open','high','low','close','volume']);df['timestamp']=pd.to_datetime(df.timestamp,unit='ms',utc=True)
 else:
  d=data['data'];df=pd.DataFrame({k:d[k] for k in ('open','high','low','close')});df['timestamp']=pd.to_datetime(d['time'],unit='s',utc=True);df['volume']=d['vol']
 for k in ('open','high','low','close','volume'):df[k]=pd.to_numeric(df[k])
 brands=['SPOT'] if r['market']=='spot' else list(engine_perp.BRANDS)
 for brand in brands:
  row={'dataset':r['file'],'market':r['market'],'timeframe':r['timeframe'],'brand':brand}
  try:
   v=engine_spot.analyze(df,r['timeframe']) if brand=='SPOT' else engine_perp.analyze(df,r['timeframe'],brand=brand)
   if v is None:row['status']='NO_PATTERN'
   else:row.update({'status':'PATTERN_FOUND','slug':v.get('slug'),'side':v.get('side'),'entry':v.get('entry'),'stop':v.get('stop'),'target':v.get('target'),'breakout':(v.get('breakout') or {}).get('status'),'spot_actionable_long':v.get('actionable_long'),'spot_direction':v.get('direction'),'spot_alert':v.get('alert')})
  except Exception as e:row.update({'status':'ERROR','error':type(e).__name__,'message':str(e)[:180]})
  out.append(row);print(json.dumps(row))
(root/'market_engine_results.json').write_text(json.dumps(out,indent=2,default=str))
