import json,math,numpy as np,pandas as pd
from analysis.patterns16 import detect_flag_pennant,detect_pivot_patterns
from analysis.viva_geometry import detect_pivot_patterns as spot_piv
R=[]
def frame(path):
 v=np.array(path,float);return pd.DataFrame({'timestamp':pd.date_range('2026-01-01',periods=len(v),freq='4h'),'open':v-.05,'close':v,'high':v+.2,'low':v-.2,'volume':1000.})
def case(name, f, expect, fn):
 try:
  a=fn();ok=expect in a;R.append({'name':name,'input':f,'expected':expect,'actual':a,'result':'PASS' if ok else 'FAIL','reason':'' if ok else 'No matching candidate in this controlled example; not proof detector fails universally.'})
 except Exception as e:R.append({'name':name,'input':f,'expected':expect,'actual':repr(e),'result':'ERROR','reason':'Exception'})
m=[100-.5*i for i in range(6)]+[97+2*i for i in range(8)]+[113-2.2*i for i in range(9)]+[93.2+2.2*i for i in range(9)]+[113-1.5*i for i in range(10)]
w=[100+.5*i for i in range(6)]+[102.5-2*i for i in range(8)]+[86.5+2.2*i for i in range(9)]+[106.3-2.2*i for i in range(9)]+[86.3+1.5*i for i in range(10)]+[99.8+i for i in range(6)]
for name,v,expected in [('double top',m,'DOUBLE_TOP'),('double bottom',w,'DOUBLE_BOTTOM')]:
 df=frame(v);case(name+' / spot',str(len(v))+' deterministic bars',expected,lambda df=df:[p.slug for p in spot_piv(df)]);case(name+' / common render',str(len(v))+' deterministic bars',expected,lambda df=df:[p['type'] for p in detect_pivot_patterns(df,1)])
# Simple pole then oscillating consolidation; traces accepted as examples, no calibration claim.
for direction in [1,-1]:
 for kind in ['FLAG','PENNANT']:
  pole=np.linspace(100,100+direction*20,30);k=np.arange(30);width=(4 if kind=='FLAG' else 4*(1-k/35));post=120 if direction==1 else 80;pause=post-direction*.12*k+width*np.sin(k*math.pi/4);d=frame(np.r_[pole,pause]);expected=kind+('_BULL' if direction==1 else '_BEAR');case(expected,'30 pole + 30 consolidation bars, atr=1',expected,lambda d=d:[p['type'] for p in detect_flag_pennant(d,1)])
print(json.dumps(R,ensure_ascii=False,indent=2))
