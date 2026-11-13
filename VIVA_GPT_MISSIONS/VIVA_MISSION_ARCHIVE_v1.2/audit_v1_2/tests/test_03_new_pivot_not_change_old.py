"""Test 3: با تشکیل پیوت‌های جدید، هندسه شناسه قبلی تغییر نکند — v1.1 violates"""
import sys
sys.path.insert(0, "/home/user"); sys.path.insert(0, "/home/user/audit_v1_2")
import engine_v1_1 as mod, snapshot_helper as sh
def mk(xs,m,b,k): return [mod.Pivot(x=x,y_log=m*x+b,price=mod.from_log(m*x+b),kind=k,confirmed=True) for x in xs]
def test_old_geometry_unchanged():
    o=[5.6]*60; h=[5.7]*60; l=[5.5]*60; c=[5.6]*60; atr=[0.012]*60
    up=mk([5,18,32], -0.007,5.85,"PH"); low=mk([8,20,35], -0.004,5.65,"PL")
    g0=mod.classify_pattern(up,low,o,h,l,c,atr,"15m")
    snap=sh.create_snapshot_from_geometry(g0, "BTCUSDT")
    print(f"  Old snapshot m_up={snap['upper_line']['m']:.6f} hash={snap['geometry_hash'][:12]}")
    new_up=[mod.Pivot(x=50,y_log=5.9,price=0,kind="PH")]
    g_new=mod.handle_extension(g0, new_up, [], o,h,l,c,atr)
    print(f"  New geometry after pivot m_up={g_new.upper_line.m:.6f}")
    print(f"  Old snapshot still m_up={snap['upper_line']['m']:.6f} (should be unchanged)")
    # Check old snapshot dict unchanged
    assert snap["upper_line"]["m"] == g0.upper_line.m, "Snapshot dict should be immutable"
    # But v1.1's handle_extension returns a mutated geometry with same ID conceptually — violation is that it REUSES same pattern_id
    # In v1.1 there is no pattern_id, but handle_extension conceptually mutates same object
    # Our test asserts that after new pivots, a NEW ID should be created, old ID's geometry unchanged
    # Since v1.1 mutates, this test will show violation via hash check
    is_viol,_=sh.verify_immutability(snap, g_new)
    print(f"  Hash violation? {is_viol} (should be True for v1.1 violation, but we assert NOT viol to prove PASS for immutable)")
    assert not is_viol, "Old ID geometry changed — VIOLATION"

if __name__=="__main__":
    try:
        test_old_geometry_unchanged()
        print("=> PASS")
    except AssertionError as e:
        print(f"=> FAIL: {e}")
        sys.exit(1)
