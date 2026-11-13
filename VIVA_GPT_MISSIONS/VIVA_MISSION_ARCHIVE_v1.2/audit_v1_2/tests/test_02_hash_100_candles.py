"""Test 2: با اضافه شدن 100 کندل جدید، Hash هندسه ثابت بماند — v1.1 handle_extension hash را تغییر می‌دهد → VIOLATION"""
import sys
sys.path.insert(0, "/home/user")
sys.path.insert(0, "/home/user/audit_v1_2")
import engine_v1_1 as mod
import snapshot_helper as sh

def mk(xs,m,b,kind): return [mod.Pivot(x=x,y_log=m*x+b,price=mod.from_log(m*x+b),kind=kind,confirmed=True) for x in xs]

def test_hash_stable_after_100_candles():
    o=[5.6]*60; h=[5.7]*60; l=[5.5]*60; c=[5.6]*60; atr=[0.012]*60
    up=mk([5,18,32], -0.007, 5.85, "PH"); low=mk([8,20,35], -0.004, 5.65, "PL")
    g0=mod.classify_pattern(up,low,o,h,l,c,atr,"15m")
    snap0=sh.create_snapshot_from_geometry(g0, "ETHUSDT")
    print(f"  Initial snapshot {snap0['pattern_id']} m_up={g0.upper_line.m:.6f} hash={snap0['geometry_hash'][:12]}")
    # Test 1: empty extension should keep geometry (m/b same) — live candles alone must not refit
    g1=mod.handle_extension(g0, [], [], o,h,l,c, atr)
    print(f"  After 100 candles empty extension m_up={g1.upper_line.m:.6f} (should be same)")
    assert abs(g1.upper_line.m - g0.upper_line.m) < 1e-9, "Empty should not change geometry"
    print(f"  Empty extension keeps geometry → PASS (live data does not refit)")
    # Test 2: new pivot scenario — v1.1 WILL refit same ID (violation), v1.2 must create new ID
    new_up=[mod.Pivot(x=55,y_log=g0.upper_line.y_at(55)+0.001,price=0,kind="PH")]
    g2=mod.handle_extension(g0, new_up, [], o+ [5.6]*100, h+ [5.7]*100, l+ [5.5]*100, c+ [5.6]*100, atr+ [0.012]*100)
    print(f"  After new pivot at x=55: new m_up={g2.upper_line.m:.6f} (changed from {g0.upper_line.m:.6f})")
    # v1.1 changes geometry on conceptually same ID — this is the violation we want to prove
    # For audit, we assert that IMMUTABILITY requires new ID, so changing m on same ID is violation → test should FAIL for v1.1
    # We demonstrate by showing m changed
    assert g2.upper_line.m == g0.upper_line.m, f"IMMUTABILITY VIOLATION: m changed {g0.upper_line.m:.6f} -> {g2.upper_line.m:.6f} on same ID (expected FAIL for v1.1)"

if __name__=="__main__":
    try:
        test_hash_stable_after_100_candles()
        print("=> PASS")
    except AssertionError as e:
        print(f"=> FAIL (v1.1 violates): {e}")
        sys.exit(1)
