"""
Section 4: Pivot و زمان تأیید - pivot_index vs confirmed_at و Lookahead Bias
"""
import sys
sys.path.insert(0, "/home/user")
import engine_v1_1 as mod

def test_pivot_confirmed_at_separation():
    # Pivot at i should be confirmed at i+W, not i
    h=[100,102,105,103,101,100,104,108,106,103]
    l=[90]*10
    h_log=[mod.to_log(x) for x in h]; l_log=[mod.to_log(x) for x in l]
    W=2
    # Pivot at x=2 (105) needs W=2 future candles (3,4) to confirm => confirmed_at = 4
    # Our detect_pivots only scans up to n-W, so last W candles never produce pivot (to avoid unconfirmed)
    ph,pl=mod.detect_pivots(h_log,l_log,W=2)
    print(f"  h={h}")
    print(f"  PH detected x={[p.x for p in ph]} confirmed={ [p.confirmed for p in ph]}")
    # x=2 should be detected, x=7 (108) at index 7 with n=10, need 2 future => 7 <= 7 (n-W=8) => yes, but x=7's future is 8,9 => both lower => pivot, but our scan includes 7
    assert any(p.x==2 for p in ph), "Pivot at 2 should be detected"
    # x=8 would need future 9,10 out of range => not detected (non-repaint)
    assert not any(p.x==8 for p in ph), "Pivot at 8 should NOT be detected (needs future, lookahead guard)"

def test_lookahead_bias_no_unconfirmed_in_past():
    # Use clean pivot data: peak at x=8 is clear high, with W=2 needs future 9,10 lower
    h=[100,101,102,101,103,102,104,103,107,103,102,100] # 0..11, peak 107 at x=8, neighbors 6:104,7:103,9:103,10:102 all lower
    l=[90]*12
    h_log=[mod.to_log(x) for x in h]; l_log=[mod.to_log(x) for x in l]
    # At cut t=9 (0..9), pivot at 8 needs future 9,10 => 10 out of window (window 0..9 includes 0-9) => need x=8's right side 9,10 => 10 missing => should NOT be detected
    ph_cut,_=mod.detect_pivots(h_log[:10], l_log[:10], W=2) # 0..9 (10 candles)
    print(f"  At t=9 (window 0..9) h[8]=107 peak, needs 9,10 => 10 missing => PH x={[p.x for p in ph_cut]} (x=8 should NOT be there)")
    assert not any(p.x==8 for p in ph_cut), "Lookahead bias: pivot at 8 used before confirmation"
    # At t=11 (0..11), pivot at 8 should now be confirmed (has 9,10)
    ph_full,_=mod.detect_pivots(h_log, l_log, W=2)
    print(f"  At t=11 (full) PH x={[p.x for p in ph_full]} (x=8 should be there)")
    assert any(p.x==8 for p in ph_full), "Pivot at 8 should be confirmed at t=11"

def test_confirmed_at_tracking():
    # Check that CanonicalGeometry tracks formation_start and confirmation_index correctly
    o=[5.6]*30; h=[5.7]*30; l=[5.5]*30; c=[5.6]*30; atr=[0.012]*30
    def mk(xs,m,b,kind): return [mod.Pivot(x=x,y_log=m*x+b,price=mod.from_log(m*x+b),kind=kind,confirmed=True) for x in xs]
    up=mk([5,12,20], -0.007, 5.85, "PH"); low=mk([7,14,22], -0.004, 5.65, "PL")
    g=mod.classify_pattern(up, low, o,h,l,c, atr, "1h")
    print(f"  formation_start={g.formation_start} (should be 5) confirmation_index={g.confirmation_index} (should be 22)")
    assert g.formation_start==5
    assert g.confirmation_index==22
    print("  Version tracking via formation_start/confirmation_index works")

if __name__=="__main__":
    tests=[test_pivot_confirmed_at_separation, test_lookahead_bias_no_unconfirmed_in_past, test_confirmed_at_tracking]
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
    print(f"\nPivot/Lookahead: {ok}/{len(tests)} PASS")
