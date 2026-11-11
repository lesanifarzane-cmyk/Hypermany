"""Independent 02 run on historical OHLCV; closed candles only, not Golden acceptance."""
import sys,os,json,hashlib,pathlib,traceback,datetime
import offline_guard
import pandas as pd
from analysis.render_kit import detect_patterns
from analysis.engine_spot import best_pattern
root=pathlib.Path(__file__).parent; prior=root/'prior'; output=root/'new_real_data';output.mkdir(exist_ok=True)
results=[]
for case,tf in [('R1','4h'),('R2','4h'),('R4','4h'),('R5','1d'),('R6','1w'),('R3','1w')]:
 try:
  if case!='R3':
   df=pd.read_csv(prior/f'{case}_binance_closed.csv'); source='Binance public spot monthly archive; prior run extracted closed OHLCV'
  else:
   raw=[]
   for p in ['okx_BTCUSDT_1Wutc_candidate.json','okx_BTCUSDT_1Wutc_older.json']:raw.extend(json.loads((prior/p).read_text())['data'])
   df=pd.DataFrame(raw,columns=['ts','open','high','low','close','volume','volCcy','volQuote','confirm']).drop_duplicates('ts').sort_values('ts');df['timestamp']=pd.to_datetime(df.ts.astype('int64'),unit='ms',utc=True);df=df[df.timestamp<pd.Timestamp('2026-10-05T00:00:00Z')][['timestamp','open','high','low','close','volume']];source='OKX public BTC-USDT spot 1Wutc; excludes forming candle'
  for col in ['open','high','low','close','volume']:df[col]=pd.to_numeric(df[col]);df['timestamp']=pd.to_datetime(df['timestamp'],utc=True)
  df=df.reset_index(drop=True);path=output/(case+'_input.csv');df.to_csv(path,index=False)
  for window in [100,150,200]:
   frame=df.tail(window).reset_index(drop=True);r={'case':case,'source':source,'timeframe':tf,'window':window,'rows':len(frame),'input_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'golden_status':'NOT VERIFIED: partial intrabar, viewport, market type and anchors unresolved'}
   try:
    hits=detect_patterns(frame,'LONG',log_axis=True);r['render_detector']=[{'type':q.get('type'),'law_slug':q.get('law_slug'),'lines':len(q.get('lines') or []),'anchors':[ln.get('points',[]) for ln in q.get('lines',[])]} for q in hits]
   except Exception as e:r['render_detector_error']=repr(e)
   try:
    p=best_pattern(frame,tf,lookback=min(window,len(frame)));r['spot_best']=None if p is None else {'slug':p.slug,'x0':p.x0,'x1':p.x1,'upper_touches':list(p.upper.touches),'lower_touches':list(p.lower.touches)}
   except Exception as e:r['spot_error']=repr(e)
   results.append(r)
 except Exception as e:results.append({'case':case,'error':repr(e),'traceback':traceback.format_exc()})
print(json.dumps({'run':'DEEP_AUDIT_02_REAL_REPLAY','utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'results':results},ensure_ascii=False,indent=2,default=str))
