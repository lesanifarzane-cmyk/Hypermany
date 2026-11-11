import os,sys,json,math,traceback
import numpy as np,pandas as pd
from analysis.render_kit import line_y,_chart_will_be_log
from analysis.geometry_law import body_cross_count,edge_is_valid,count_touches
from analysis.geometry_v2 import touch_census
from analysis.pattern_law import pair_metrics,classify_pair,common_window,evidence_window
from analysis.indicators import pivots
from analysis.execution_integrity_r29 import causal_pivots
from analysis.patterns16 import detect_pivot_patterns,detect_flag_pennant
from bot.messages_v7 import pattern_frame_anchors
records=[]
def test(name,inp,expected,fn,ok=lambda a,e:a==e):
 try:
  a=fn(); success=bool(ok(a,expected)); records.append(dict(name=name,input=inp,expected=expected,actual=a,result='PASS' if success else 'FAIL',reason='' if success else 'Observed result differs from stated contract/expectation.'))
 except Exception as x: records.append(dict(name=name,input=inp,expected=expected,actual=f'{type(x).__name__}: {x}',result='ERROR',reason=traceback.format_exc(limit=2)))
def candle(vals):
 x=np.asarray(vals,float);return pd.DataFrame({'timestamp':pd.date_range('2026-01-01',periods=len(x),freq='4h'),'open':x,'close':x,'high':x+0.1,'low':x-0.1,'volume':1.})
def logline(p,a=0):return dict(log_fit=True,log_slope=a/math.log(10),log_intercept=math.log10(p),slope=0.,intercept=p,x0=0,x1=99)
test('log price roundtrip','ln/exp encoded as base10 renderer; p=0.00001',1e-5,lambda:line_y(logline(1e-5),0),lambda a,e:math.isclose(a,e,rel_tol=1e-12))
test('line scaling invariance','same ln slope, p scaled 100x',100.,lambda:line_y(logline(100.,.002),20)/line_y(logline(1.,.002),20),lambda a,e:math.isclose(a,e,rel_tol=1e-12))
test('invalid finite slope gate','edge with NaN slope and two anchors',False,lambda:edge_is_valid({'slope':float('nan'),'anchors':[{'index':1},{'index':2}]})[0])
test('negative index anchor','edge with index -1 and 2',False,lambda:edge_is_valid({'slope':0.,'anchors':[{'index':-1},{'index':2}]})[0])
test('positive out-of-window anchor','anchors 2 and 200, data length 100; edge_is_valid lacks window input',False,lambda:edge_is_valid({'slope':0.,'anchors':[{'index':2},{'index':200}]})[0])
test('touch clustering','index 1,2,10 with dedup_bars=3',2,lambda:count_touches([1,2,10],dedup_bars=3))
test('adjacent-run touch clustering','high touches consecutive bars 1..8, tolerance 0.28 ATR',1,lambda:touch_census(pd.DataFrame({'open':[9.]*12,'close':[9.]*12,'high':[9.]+[10.]*8+[9.]*3,'low':[8.]*12}),{'slope':0.,'intercept':10.},'HIGH')['touches'])
test('body normal below resistance','linear resistance 10, candle body 8.8..9.1 under line',0,lambda:body_cross_count({'slope':0,'intercept':10,'log_fit':False},[{'open':9,'close':9.1,'high':9.5,'low':8.8}],atr=1)['body_breaks'])
test('wick touches resistance','linear resistance 10, wick [8.8,10.1], body under',1,lambda:body_cross_count({'slope':0,'intercept':10,'log_fit':False},[{'open':9,'close':9.1,'high':10.1,'low':8.8}],atr=1)['wick_touches'])
test('log line body crossing uses correct coefficients','base10 horizontal log line at 10, body under',0,lambda:body_cross_count({'slope':0,'intercept':10,'log_fit':True,'log_slope':0,'log_intercept':1},[{'open':9,'close':9.1,'high':9.5,'low':8.8}],atr=1)['body_breaks'])
df=candle([1,2,5,2,1,1,1]);test('pivot confirmation prefix','i=2 high, right=2, only bars through i+1',False,lambda:any(p['index']==2 for p in pivots(df.iloc[:4],2,2)[0]));test('pivot confirmation after right bars','i=2 high, right=2, bars through i+2',True,lambda:any(p['index']==2 for p in pivots(df.iloc[:5],2,2)[0]));test('causal pivot timestamp','pivot at index 2 with right=2',str(df.timestamp.iloc[4].isoformat()),lambda:next(p.confirmation_timestamp for p in causal_pivots(df.iloc[:5],'4h',2,2) if p.kind=='HIGH' and p.index==2))
D=candle(np.ones(100)*10);t=D.timestamp
up={'slope':0.,'intercept':12.,'x0':0,'x1':99,'points':[{'ts':str(t[i]),'price':12} for i in (10,50,90)]};lo={'slope':0.,'intercept':8.,'x0':0,'x1':99,'points':[{'ts':str(t[i]),'price':8} for i in (10,50,90)]}
test('pair dict touch provenance','serialized dictionary with 3 points per side',3,lambda:pair_metrics(up,lo,99,df=D).get('touches_u'))
test('rectangle classification dict anchors','two horizontal lines each 3 anchor timestamps','RECTANGLE',lambda:classify_pair(pair_metrics(up,lo,99,df=D),{}))
a={**up,'points':[{'ts':str(t[i])} for i in (5,20)]};b={**lo,'points':[{'ts':str(t[i])} for i in (70,90)]};test('non-overlap','upper pts 5..20 lower 70..90',False,lambda:common_window(a,b,99,df=D)['common'])
old={**up,'points':[{'ts':str(t[0]-pd.Timedelta(days=100))},{'ts':str(t[10])}]};test('out-of-frame timestamp clamping','one point 100 days before view',0,lambda:evidence_window(old,99,df=D)[0]);test('frame anchor exclude outside','pattern one off-frame and one at row10',[10],lambda:pattern_frame_anchors({'render_patterns':[{'type':'X','lines':[{'points':[{'ts':str(t[0]-pd.Timedelta(days=100))},{'ts':str(t[10])}]}]}]},t))
def classify_edges(us,ui,ls,li):
 u={'slope':us,'intercept':ui,'x0':0,'x1':99};l={'slope':ls,'intercept':li,'x0':0,'x1':99};m=pair_metrics(u,l,99);return classify_pair(m,{})
test('falling wedge','linear price upper 160-.3x lower 100-.1x','WEDGE_FALLING',lambda:classify_edges(-.3,160,-.1,100));test('ascending triangle','upper 130 lower 90+.2x','TRIANGLE_ASCENDING',lambda:classify_edges(0,130,.2,90));test('symmetric triangle','upper 130-.1x lower 90+.1x','TRIANGLE_SYMMETRICAL',lambda:classify_edges(-.1,130,.1,90));test('ascending channel','parallel price edges upper100+.1x lower90+.1x','CHANNEL_ASCENDING',lambda:classify_edges(.1,100,.1,90));test('divergence not wedge','upper100+.1x lower90-.1x',True,lambda:'WEDGE' not in classify_edges(.1,100,-.1,90))
test('pivot-only active detector','calling retired detector on synthetic tape',[ ],lambda:detect_pivot_patterns(df,1))
test('flag pole absent','flat synthetic 100 bars, no impulse',[],lambda:detect_flag_pennant(D,1))
class C: metadata={}
test('zero price must not fallback linear','OHLC low includes zero',True,lambda:_chart_will_be_log(C(),pd.DataFrame({'low':[0,9],'high':[1,10]})))
print(json.dumps(records,ensure_ascii=False,indent=2,default=str));print('SUMMARY',len(records),'PASS',sum(r['result']=='PASS' for r in records),'FAIL',sum(r['result']=='FAIL' for r in records),'ERROR',sum(r['result']=='ERROR' for r in records),file=sys.stderr)
