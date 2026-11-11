import sys,json,pathlib,pandas as pd
from analysis.render_kit import detect_patterns
root=pathlib.Path(__file__).parent; raw=json.loads((root/'BTC_USDT_Hour4.json').read_text())['data']; df=pd.DataFrame({k:raw[k] for k in ('open','high','low','close')});df['volume']=raw['vol'];df['timestamp']=pd.to_datetime(raw['time'],unit='s',utc=True);df=df.tail(300).reset_index(drop=True)
events=[]
def trace(frame,event,arg):
 if event!='line' or not frame.f_code.co_filename.endswith('/analysis/render_kit.py') or frame.f_code.co_name!='detect_patterns':return trace
 line=frame.f_lineno; d=frame.f_locals
 if line in (885,894,902,904,905,907,929):
  it=d.get('_item') or {}; ln=d.get('_ln') or {}; events.append({'line':line,'type':it.get('type'),'current_side':ln.get('side'),'current_x0':ln.get('x0'),'n_original':len(d.get('_lns',[])),'n_good':len(d.get('_good',[])),'seen':len(d.get('_seen',[])),'duplicate':d.get('_dup')})
 return trace
sys.settrace(trace); out=detect_patterns(df,log_axis=False,include_past_market=True);sys.settrace(None);(root/'btc_filter_trace.json').write_text(json.dumps(events,indent=2));print(json.dumps(events,indent=2))
