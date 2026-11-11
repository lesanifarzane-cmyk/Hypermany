import pathlib,zipfile,pandas as pd,json,hashlib,datetime
from analysis.render_kit import detect_patterns
from analysis.engine_spot import best_pattern
root=pathlib.Path('/home/user/work/viva-audit/deep_audit_01'); raw=root/'binance_public'; reports=[]
cases=[('R1','BTCUSDT','4h','2026-09-21T08:17:00Z'),('R2','BTCUSDT','4h','2026-10-06T15:26:00Z'),('R4','BTCUSDT','4h','2026-10-07T14:17:00Z'),('R5','ETHUSDT','1d','2026-10-21T04:48:00Z'),('R6','PEPEUSDT','1w','2026-10-23T14:47:00Z')]
for name,sym,tf,dt in cases:
 files=sorted(raw.glob(f'{sym}-{tf}-*.zip')); rows=[]
 for f in files:
  with zipfile.ZipFile(f) as z:
   for line in z.read(z.namelist()[0]).decode().splitlines():
    fields=line.split(',')
    try:int(fields[0]);rows.append(fields[:7])
    except ValueError:pass
 frame=pd.DataFrame(rows,columns=['open_time','open','high','low','close','volume','close_time']).drop_duplicates('open_time').sort_values('open_time').reset_index(drop=True)
 frame['timestamp']=pd.to_datetime(frame.open_time.astype('int64'),unit='us',utc=True)
 frame['end']=pd.to_datetime(frame.close_time.astype('int64'),unit='us',utc=True)
 for c in ('open','high','low','close','volume'):frame[c]=frame[c].astype(float)
 snapshot=pd.Timestamp(dt); closed=frame[frame['end']<snapshot].copy();forming=frame[(frame.timestamp<=snapshot)&(frame['end']>=snapshot)]
 closed=closed.tail(300).reset_index(drop=True);path=root/f'{name}_binance_closed.csv';closed[['timestamp','open','high','low','close','volume']].to_csv(path,index=False)
 report={'case':name,'symbol':sym,'tf':tf,'source':'Binance public monthly archive spot, UTC candles','snapshot_utc_inferred':dt,'snapshot_note':'UTC inferred by reading image UTC+5; user confirmation recommended','utc_start':str(closed.timestamp.iloc[0]) if len(closed) else None,'utc_end':str(closed.timestamp.iloc[-1]) if len(closed) else None,'count':len(closed),'dataset_path':str(path),'dataset_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'forming_candle':forming[['timestamp','end','open','high','low','close']].astype(str).to_dict('records'),'forming_caveat':'final OHLC after publication not used; partial intrabar unavailable','render_detection':None,'spot_detection':None}
 try:
  rr=detect_patterns(closed,'LONG',log_axis=True);report['render_detection']=[{'type':q.get('type'),'law_slug':q.get('law_slug'),'edges':len(q.get('lines') or []),'points':[[{'ts':p.get('ts'),'price':p.get('price')} for p in ln.get('points',[])] for ln in q.get('lines',[])]} for q in rr]
 except Exception as e:report['render_detection_error']=repr(e)
 try:
  p=best_pattern(closed,tf);report['spot_detection']=None if p is None else {'slug':p.slug,'start':p.x0,'end':p.x1,'upper_touches':p.upper.touches,'lower_touches':p.lower.touches}
 except Exception as e:report['spot_detection_error']=repr(e)
 reports.append(report)
print(json.dumps(reports,ensure_ascii=False,indent=2,default=str))
