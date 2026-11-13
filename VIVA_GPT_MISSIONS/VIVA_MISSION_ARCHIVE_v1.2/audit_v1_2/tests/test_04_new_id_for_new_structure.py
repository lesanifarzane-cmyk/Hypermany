"""Test 4: با ایجاد ساختار جدید، شناسه جدید مستقل تولید شود — v1.1 has no ID concept"""
import sys
sys.path.insert(0,"/home/user"); sys.path.insert(0,"/home/user/audit_v1_2")
import engine_v1_1 as mod, snapshot_helper as sh
def mk(xs,m,b,k): return [mod.Pivot(x=x,y_log=m*x+b,price=mod.from_log(m*x+b),kind=k,confirmed=True) for x in xs]
def test_new_id():
    o=[5.6]*60; h=[5.7]*60; l=[5.5]*60; c=[5.6]*60; atr=[0.012]*60
    up1=mk([5,18,32], -0.007,5.85,"PH"); low1=mk([8,20,35], -0.004,5.65,"PL")
    g1=mod.classify_pattern(up1,low1,o,h,l,c,atr,"15m")
    s1=sh.create_snapshot_from_geometry(g1, "BTCUSDT")
    # New distinct structure: different slopes
    up2=mk([40,55,70], -0.005,5.9,"PH"); low2=mk([42,58,72], -0.003,5.7,"PL")
    g2=mod.classify_pattern(up2,low2,o,h,l,c,atr,"15m")
    s2=sh.create_snapshot_from_geometry(g2, "BTCUSDT")
    print(f"  ID1={s1['pattern_id']} hash={s1['geometry_hash'][:8]}")
    print(f"  ID2={s2['pattern_id']} hash={s2['geometry_hash'][:8]}")
    assert s1["pattern_id"] != s2["pattern_id"], "New structure must have new ID"
    assert s1["geometry_hash"] != s2["geometry_hash"], "Different geometry must have different hash"
    # Check v1.1 engine has no native ID generation
    has_id = hasattr(g1, "pattern_id")
    print(f"  v1.1 has native pattern_id? {has_id} (expected False — violation)")
    assert has_id, "v1.1 should have pattern_id (will FAIL to prove NOT FIXED)"

if __name__=="__main__":
    try:
        test_new_id()
        print("=> PASS")
    except AssertionError as e:
        print(f"=> FAIL: {e}")
        sys.exit(1)
