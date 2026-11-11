import json,copy,pathlib,hashlib,pandas as pd
import data.fetcher
data.fetcher.get_klines=lambda *a,**k:None
from analysis.render_kit import detect_patterns
from analysis.models import SignalCandidate
from bot.messages_v7 import generate_chart
root=pathlib.Path(__file__).parent; raw=(root/'BTC_USDT_Hour4.json').read_bytes(); assert hashlib.sha256(raw).hexdigest()=='92a22442df81f979efdbc50facac76304ab7f707c259000022696a55b6282dff';d=json.loads(raw)['data'];df=pd.DataFrame({k:d[k] for k in ('open','high','low','close')});df['volume']=d['vol'];df['timestamp']=pd.to_datetime(d['time'],unit='s',utc=True);df=df.tail(300).reset_index(drop=True);pats=detect_patterns(df,log_axis=False,include_past_market=True);orig=copy.deepcopy(pats);px=float(df.close.iloc[-1]);candidate=SignalCandidate(signal_id='audit-geometry',symbol='BTCUSDT',style='SWING',setup_code='PINVAL',setup_name='PINVAL',strategy_fa='audit',direction='LONG',score=7,status='WATCH',entry_zone_bottom=px*.999,entry_zone_top=px*1.001,planned_entry=px,sl=px*.98,tp1=px*1.02,tp2=px*1.04,rr_tp1=1,rr_tp2=2,bias='LONG',trigger_timeframe='4h',market={'asset_class':'CRYPTO','venue':'OURBIT'},metadata={'market':'FUTURES','engine':'SWING','render_patterns':pats,'pattern_frame_bars':300,'pattern_frame_offset':0})
png=generate_chart(df,candidate,confirmed=False);after=candidate.metadata.get('render_patterns') or []
def s(ps):return [{'type':p.get('type'),'lines':[{'side':l.get('side'),'x0':l.get('x0'),'x1':l.get('x1'),'slope':l.get('slope'),'intercept':l.get('intercept'),'points':len(l.get('points') or [])} for l in (p.get('lines') or [])]} for p in ps]
result={'detector_before_render':s(orig),'caller_list_after_render':s(pats),'metadata_after_render':s(after),'png_bytes':len(png or b''),'png_sha256':hashlib.sha256(png).hexdigest() if png else None}; (root/'renderer_mutation.json').write_text(json.dumps(result,indent=2,default=str));print(json.dumps(result,indent=2,default=str))
