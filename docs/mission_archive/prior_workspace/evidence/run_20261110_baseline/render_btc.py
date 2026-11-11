import json,pathlib,sys,hashlib
import pandas as pd
import data.fetcher
data.fetcher.get_klines=lambda *a, **k: None
from analysis.render_kit import detect_patterns
from analysis.models import SignalCandidate
from bot.messages_v7 import generate_chart
root=pathlib.Path(__file__).parent;raw=json.loads((root/'BTC_USDT_Hour4.json').read_text())['data'];df=pd.DataFrame({k:raw[k] for k in ('open','high','low','close')});df['volume']=raw['vol'];df['timestamp']=pd.to_datetime(raw['time'],unit='s',utc=True);df=df.tail(300).reset_index(drop=True)
patterns=detect_patterns(df,log_axis=False,include_past_market=True); px=float(df.close.iloc[-1]); c=SignalCandidate(signal_id='audit-btc4h',symbol='BTCUSDT',style='SWING',setup_code='PINVAL',setup_name='PINVAL',strategy_fa='audit',direction='LONG',score=7,status='WATCH',entry_zone_bottom=px*.999,entry_zone_top=px*1.001,planned_entry=px,sl=px*.98,tp1=px*1.02,tp2=px*1.04,rr_tp1=1,rr_tp2=2,bias='LONG',trigger_timeframe='4h',market={'asset_class':'CRYPTO','venue':'OURBIT'},metadata={'market':'FUTURES','engine':'SWING','render_patterns':patterns,'pattern_frame_bars':300,'pattern_frame_offset':0})
out=generate_chart(df,c,confirmed=False);print('generated',bool(out),'bytes',len(out or b''),'detector types',[(p.get('type'),len(p.get('lines') or [])) for p in patterns]);
if out:(root/('btc_'+sys.argv[1]+'.png')).write_bytes(out);print('sha256',hashlib.sha256(out).hexdigest())
