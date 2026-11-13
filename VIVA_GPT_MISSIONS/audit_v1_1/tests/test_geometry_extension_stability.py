"""
Section 3: هندسه و Extension - ثبات خطوط پس از CONFIRMED
"""
import sys
sys.path.insert(0, "/home/user")
import engine_v1_1 as mod

def _mk(xs,m,b,kind):
    return [mod.Pivot(x=x,y_log=m*x+b,price=mod.from_log(m*x+b),kind=kind,confirmed=True) for x in xs]

def test_stability_after_confirmed_no_change():
    o=[5.6]*60; h=[5.7]*60; l=[5.5]*60; c=[5.6]*60; atr=[0.012]*60
    up=_mk([5,18,32], -0.007, 5.85, "PH"); low=_mk([8,20,35], -0.004, 5.65, "PL")
    g0=mod.classify_pattern(up, low, o,h,l,c, atr, "1h")
    assert g0.current_state=="CONFIRMED"
    m0_up=g0.upper_line.m; b0_up=g0.upper_line.b
    # Call handle_extension with empty new (no change) => should be identical
    g1=mod.handle_extension(g0, [], [], o,h,l,c, atr)
    print(f"  No new pivots: m_up {m0_up:.6f} -> {g1.upper_line.m:.6f} (should be identical)")
    assert abs(g1.upper_line.m - m0_up) < 1e-9 and abs(g1.upper_line.b - b0_up) < 1e-9, "Geometry changed without new pivots"

def test_change_pivot_same_x_order():
    o=[5.6]*60; h=[5.7]*60; l=[5.5]*60; c=[5.6]*60; atr=[0.012]*60
    up=_mk([5,18,32], -0.007, 5.85, "PH")
    low=_mk([8,20,35], -0.004, 5.65, "PL")
    g0=mod.classify_pattern(up, low, o,h,l,c, atr, "1h")
    # Reverse order input should give same result (sorted by x)
    up_rev=list(reversed(up))
    g_rev=mod.classify_pattern(up_rev, low, o,h,l,c, atr, "1h")
    print(f"  Original up x={ [p.x for p in g0.upper_anchor_pivots]} vs reversed input")
    print(f"  m_up original {g0.upper_line.m:.6f} reversed {g_rev.upper_line.m:.6f}")
    assert abs(g0.upper_line.m - g_rev.upper_line.m) <1e-9

def test_merge_and_refit_versioned():
    o=[5.6]*60; h=[5.7]*60; l=[5.5]*60; c=[5.6]*60; atr=[0.012]*60
    up=_mk([5,18,32], -0.007, 5.85, "PH"); low=_mk([8,20,35], -0.004, 5.65, "PL")
    g0=mod.classify_pattern(up, low, o,h,l,c, atr, "1h")
    # Add new pivot that slightly changes slope: should be tracked as new version
    new_up=[mod.Pivot(x=45,y_log= g0.upper_line.y_at(45) -0.02, price=0,kind="PH")] # lower than line => slope more steep
    g1=mod.handle_extension(g0, new_up, [], o,h,l,c, atr)
    print(f"  Before m_up={g0.upper_line.m:.6f} after m_up={g1.upper_line.m:.6f}")
    print(f"  Before x_end={g0.confirmation_index} after {g1.confirmation_index} (should extend)")
    assert g1.confirmation_index > g0.confirmation_index, "Extension should increase confirmation_index"
    assert len(g1.upper_anchor_pivots) == 4
    # Version tracking: we can hash geometry
    h0=hash((round(g0.upper_line.m,6), round(g0.upper_line.b,6)))
    h1=hash((round(g1.upper_line.m,6), round(g1.upper_line.b,6)))
    print(f"  Geometry hash changed {h0} -> {h1} (versioned)")
    assert h0 != h1

def test_touch_reduction_after_refit():
    o=[5.6]*60; h=[5.7]*60; l=[5.5]*60; c=[5.6]*60; atr=[0.012]*60
    up=_mk([5,18,32], -0.007, 5.85, "PH"); low=_mk([8,20,35], -0.004, 5.65, "PL")
    g0=mod.classify_pattern(up, low, o,h,l,c, atr, "1h")
    assert g0.current_state=="CONFIRMED" and g0.independent_touch_events["upper"]==3
    # Add outlier that shifts line so old pivot 5 falls out of tolerance (residual >0.25*ATR)
    # Create far point at x=40 with y much higher
    outlier=[mod.Pivot(x=40,y_log=6.2,price=0,kind="PH")]
    g1=mod.handle_extension(g0, outlier, [], o,h,l,c, atr)
    print(f"  Before touches upper={g0.independent_touch_events['upper']} after={g1.independent_touch_events['upper']}")
    print(f"  Before state={g0.current_state} after={g1.current_state} reason={g1.invalidation_reason}")
    # Should downgrade due to RMS or width or touch reduction
    assert g1.current_state in ("INVALIDATED","CANDIDATE","FORMING"), "Outlier should downgrade"

if __name__=="__main__":
    tests=[test_stability_after_confirmed_no_change, test_change_pivot_same_x_order, test_merge_and_refit_versioned, test_touch_reduction_after_refit]
    ok=0
    for t in tests:
        try:
            print(f"\n[TEST] {t.__name__}")
            t()
            print("  => PASS")
            ok+=1
        except AssertionError as e:
            print(f"  => FAIL: {e}")
            import sys; sys.exit(1)
    print(f"\nGeometry/Extension: {ok}/{len(tests)} PASS")
