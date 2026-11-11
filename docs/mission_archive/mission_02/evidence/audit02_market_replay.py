import offline_guard,json,pathlib,hashlib,pandas as pd,datetime
from analysis import engine_spot,engine_perp
root=pathlib.Path(__file__).parent; inp=root/'market_inputs';out=[]
for item in json.loads((inp/'independent_manifest.json').read_text()):
 if 'file' not in item:out.append({'item':item,'status':'SOURCE_UNAVAILABLE'});continue
 raw=(inp/item['file']).read_bytes();actual=hashlib.sha256(raw).hexdigest();assert actual==item['sha256']; data=json.loads(raw)
 if item['market']=='spot':
  df=pd.DataFrame([[x[0],x[1],x[2],x[3],x[4],x[5]] for x in data],columns=['timestamp','open','high','low','close','volume']);df.timestamp=pd.to_datetime(df.timestamp,unit='ms',utc=True)
 else:
  d=data['data'];df=pd.DataFrame({k:d[k] for k in ['open','high','low','close']});df['timestamp']=pd.to_datetime(d['time'],unit='s',utc=True);df['volume']=d['vol']
 for k in ['open','high','low','close','volume']:df[k]=pd.to_numeric(df[k])
 df.to_csv(root/'new_real_data'/(item['file']+'.csv'),index=False)
 for brand in (['SPOT'] if item['market']=='spot' else list(engine_perp.BRANDS)):
  row={'dataset':item['file'],'source':item['url'],'source_sha256':actual,'market':item['market'],'tf':item['timeframe'],'brand':brand,'n':len(df),'note':'data snapshot may include last incomplete candle; not Golden or proof of live wiring'}
  try:
   v=engine_spot.analyze(df,item['timeframe']) if brand=='SPOT' else engine_perp.analyze(df,item['timeframe'],brand=brand)
   if v is None:row['status']='NO_PATTERN'
   else:row.update(status='RETURNED',slug=v.get('slug'),side=v.get('side'),breakout=(v.get('breakout') or {}).get('status'),spot_actionable_long=v.get('actionable_long'))
  except Exception as ex:row.update(status='ERROR',error=repr(ex))
  out.append(row)
print(json.dumps({'utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'results':out},indent=2,default=str))
