"""Rebuild PEPE weekly candles from raw Binance archives, detect ms/us per row."""
import sys,json,zipfile,glob,hashlib,pathlib,datetime
import offline_guard
import pandas as pd
from analysis.render_kit import detect_patterns
from analysis.engine_spot import best_pattern
root=pathlib.Path(__file__).parent; rows=[]; files=sorted((root/'prior/binance_public').glob('PEPEUSDT-1w-*.zip'));units={'ms':0,'us':0}
for p in files:
 with zipfile.ZipFile(p) as z:
  for line in z.read(z.namelist()[0]).decode().splitlines():
   a=line.split(',')
   try:t=int(a[0]);end=int(a[6])
   except ValueError:continue
   unit='us' if t>=10**14 else 'ms';units[unit]+=1
   rows.append({'timestamp':pd.to_datetime(t,unit=unit,utc=True),'end':pd.to_datetime(end,unit=unit,utc=True),'open':float(a[1]),'high':float(a[2]),'low':float(a[3]),'close':float(a[4]),'volume':float(a[5])})
df=pd.DataFrame(rows).drop_duplicates('timestamp').sort_values('timestamp');df=df[df.end<pd.Timestamp('2026-10-23T14:47:00Z')].tail(300).reset_index(drop=True); out=root/'new_real_data/R6_ms_us_normalized.csv';df[['timestamp','open','high','low','close','volume']].to_csv(out,index=False)
r={'case':'R6','date_units_count':units,'source_archives':len(files),'start':str(df.timestamp.iloc[0]),'end':str(df.timestamp.iloc[-1]),'n':len(df),'sha256':hashlib.sha256(out.read_bytes()).hexdigest(),'case_note':'closed candle only, inferred snapshot; not Golden','windows':[]}
for w in (100,150,200):
 f=df.tail(w).reset_index(drop=True); z={'window':w,'rows':len(f)}
 try:z['render_detector']=[{'type':p.get('type'),'lines':len(p.get('lines') or []),'anchors':[ln.get('points',[]) for ln in p.get('lines',[])]} for p in detect_patterns(f,'LONG',log_axis=True)]
 except Exception as e:z['render_error']=repr(e)
 try:
  b=best_pattern(f,'1w',lookback=min(w,len(f)));z['spot_best']=None if b is None else {'slug':b.slug,'upper_touches':list(b.upper.touches),'lower_touches':list(b.lower.touches)}
 except Exception as e:z['spot_error']=repr(e)
 r['windows'].append(z)
print(json.dumps(r,indent=2,default=str))
