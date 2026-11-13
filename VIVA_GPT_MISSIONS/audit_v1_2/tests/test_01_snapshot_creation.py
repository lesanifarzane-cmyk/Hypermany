"""Test 1: Snapshot پس از هشدار اولیه ساخته شود و Hash ذخیره شود — v1.1 باید FAIL چون snapshot ندارد"""
import sys
sys.path.insert(0, "/home/user")
sys.path.insert(0, "/home/user/audit_v1_2")
import engine_v1_1 as mod
import snapshot_helper as sh

def test_snapshot_creation_exists():
    # v1.1 geometry has no pattern_id, no geometry_hash
    up=[mod.Pivot(x=5,y_log=-0.007*5+5.85,price=0,kind="PH"), mod.Pivot(x=18,y_log=-0.007*18+5.85,price=0,kind="PH"), mod.Pivot(x=32,y_log=-0.007*32+5.85,price=0,kind="PH")]
    # Fix: use helper to create pivots correctly
    def mk(xs,m,b,kind): return [mod.Pivot(x=x,y_log=m*x+b,price=mod.from_log(m*x+b),kind=kind,confirmed=True) for x in xs]
    up=mk([5,18,32], -0.007, 5.85, "PH"); low=mk([8,20,35], -0.004, 5.65, "PL")
    o=[5.6]*50; h=[5.7]*50; l=[5.5]*50; c=[5.6]*50; atr=[0.012]*50
    g=mod.classify_pattern(up,low,o,h,l,c,atr,"15m")
    print(f"  v1.1 geometry: pattern_type={g.pattern_type} state={g.current_state}")
    print(f"  Has pattern_id attr? {hasattr(g,'pattern_id')}")
    print(f"  Has geometry_hash? {hasattr(g,'geometry_hash')}")
    # v1.1 should NOT have these — this is the violation
    has_snapshot_fields = hasattr(g, 'pattern_id') and hasattr(g, 'geometry_hash')
    if not has_snapshot_fields:
        print("  v1.1 MISSING snapshot fields → test demonstrates NOT FIXED (as expected for audit)")
        # For audit, we create snapshot via helper to show what v1.2 SHOULD do, then assert v1.1 lacks it
        snap = sh.create_snapshot_from_geometry(g, "BTCUSDT", "PERPETUAL")
        print(f"  Reference snapshot created: pattern_id={snap['pattern_id']} geometry_hash={snap['geometry_hash'][:12]}...")
        assert "pattern_id" in snap and "geometry_hash" in snap, "Helper should create snapshot"
        # Now assert that v1.1 itself lacks it → This test documents violation, so we make it FAIL to show NOT FIXED
        # To make audit explicit, we assert that v1.1 SHOULD have it, so it fails
        assert has_snapshot_fields, "v1.1 MISSING Snapshot fields — IMMUTABILITY VIOLATION (expected FAIL for audit)"
    else:
        print("  v1.1 has snapshot — PASS")

if __name__=="__main__":
    try:
        test_snapshot_creation_exists()
        print("=> PASS (unexpected, v1.1 has snapshot)")
    except AssertionError as e:
        print(f"=> FAIL (expected for v1.1): {e}")
        sys.exit(1)
