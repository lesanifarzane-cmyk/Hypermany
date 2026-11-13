"""
FIX_5-9: slope unified, rectangle debiased, pivot equal, ATR zero, trendline fitting
"""
import sys
sys.path.insert(0, "/home/user")
import engine_v1_1 as mod

def test_fix5_slope_unified():
    print("  FIX_5: m=0.0003 ATR=0.01 => m_norm=0.03 <=0.12 => STATIC")
    assert mod.classify_slope(0.0003, 0.01)=="STATIC", "Should be STATIC"
    print("    PASS: STATIC")
    assert mod.classify_slope(0.003, 0.01)=="ASCENDING", "0.003/0.01=0.3 >0.22 => ASCENDING"
    print("    PASS: ASCENDING 0.003/0.01=0.3")
    assert mod.classify_slope(-0.003, 0.01)=="DESCENDING"
    print("    PASS: DESCENDING")
    # raw fallback when ATR None
    assert mod.classify_slope(0.0001, None)=="STATIC"
    print("    PASS: raw fallback STATIC 0.0001")

def test_fix6_rectangle_debiased():
    o=[5.6]*50; h=[5.7]*50; l=[5.5]*50; c=[5.6]*50; atr=[0.012]*50
    def mk(xs,m,b,kind): return [mod.Pivot(x=x,y_log=m*x+b,price=mod.from_log(m*x+b),kind=kind,confirmed=True) for x in xs]
    up=mk([5,18,32],0.00005,5.8,"PH"); low=mk([8,20,35],0.00004,5.6,"PL")
    g_neutral=mod.classify_pattern(up,low,o,h,l,c,atr,"1h",None)
    print(f"  Neutral prior => {g_neutral.pattern_type} (expected RECTANGLE)")
    assert g_neutral.pattern_type=="RECTANGLE", f"Got {g_neutral.pattern_type}"
    g_up=mod.classify_pattern(up,low,o,h,l,c,atr,"1h",{"direction":"UP"})
    print(f"  UP prior => {g_up.pattern_type} (expected BULL_RECT)")
    assert g_up.pattern_type=="BULL_RECT"
    g_down=mod.classify_pattern(up,low,o,h,l,c,atr,"1h",{"direction":"DOWN"})
    print(f"  DOWN prior => {g_down.pattern_type} (expected BEAR_RECT)")
    assert g_down.pattern_type=="BEAR_RECT"

def test_fix7_pivot_equal_highs():
    # equal highs separated by lower
    h_log=[mod.to_log(100)]*10
    l_log=[mod.to_log(90)]*10
    h_log[3]=mod.to_log(105); h_log[4]=mod.to_log(101); h_log[5]=mod.to_log(105)
    ph,pl=mod.detect_pivots(h_log,l_log,W=1)
    print(f"  Equal highs at x=3,5 with low between => PH len={len(ph)} x={[p.x for p in ph]}")
    assert len(ph)==2 and 3 in [p.x for p in ph] and 5 in [p.x for p in ph], "Equal highs not detected"
    # flat plateau: 3 equal highs contiguous with same neighbors flat => with ge_all & gt_one, edges may be considered pivot
    # Our current logic gives 2 at edges (x=3 and 5) which is acceptable (plateau edges as pivots)
    h2=[mod.to_log(100)]*10
    h2[3]=mod.to_log(105); h2[4]=mod.to_log(105); h2[5]=mod.to_log(105)
    ph2,_=mod.detect_pivots(h2,l_log,W=1)
    print(f"  Flat plateau 3 equal highs => PH len={len(ph2)} x={[p.x for p in ph2]} (expected 2 at edges, plateau edges as pivots is acceptable)")
    # With ge_all & gt_one, plateau edges where neighbor is lower (100) will be pivot
    assert len(ph2)==2, f"Flat plateau should give 2 edge pivots, got {len(ph2)}"

def test_fix8_atr_zero_guard():
    o=[5.6]*20; h=[5.6]*20; l=[5.6]*20; c=[5.6]*20 # all same => ATR 0
    atr=mod.compute_atr_log([mod.to_log(x) for x in h],[mod.to_log(x) for x in l],[mod.to_log(x) for x in c])
    print(f"  ATR zero case computed atr[0]={atr[0]:.6f}")
    # Should not crash, and fitting should fallback to 0.01
    up=[mod.Pivot(x=5,y_log=5.8,price=0,kind="PH"), mod.Pivot(x=10,y_log=5.81,price=0,kind="PH"), mod.Pivot(x=15,y_log=5.82,price=0,kind="PH")]
    low=[mod.Pivot(x=6,y_log=5.6,price=0,kind="PL"), mod.Pivot(x=11,y_log=5.61,price=0,kind="PL"), mod.Pivot(x=16,y_log=5.62,price=0,kind="PL")]
    g=mod.classify_pattern(up,low,o,h,l,c,atr,"1h")
    print(f"  Classify with ATR~0 => pattern={g.pattern_type} state={g.current_state} (no crash)")
    assert g is not None

def test_fix9_trendline_fitting_on_independent():
    # 3 close pivots should give 1 independent => single trendline should be FORMING not CANDIDATE
    pivs=[mod.Pivot(x=10,y_log=5.0,price=0,kind="PH"), mod.Pivot(x=11,y_log=5.001,price=0,kind="PH"), mod.Pivot(x=12,y_log=5.002,price=0,kind="PH")]
    atr=[0.01]*20
    res=mod.detect_single_trendline(pivs, atr, 20)
    print(f"  3 close pivots => independent_count={res.get('independent_count')} touches={res.get('touches')} state={res.get('state')}")
    # With fix, should be FORMING due to insufficient independent (1 <2)
    assert res["state"]=="FORMING" or res["touches"]<2, "Should be FORMING due to clustering"
    # 3 spaced should be CANDIDATE/CONFIRMED
    pivs2=[mod.Pivot(x=5,y_log=5.0,price=0,kind="PH"), mod.Pivot(x=15,y_log=5.1,price=0,kind="PH"), mod.Pivot(x=25,y_log=5.2,price=0,kind="PH")]
    res2=mod.detect_single_trendline(pivs2, atr, 30)
    print(f"  3 spaced => state={res2['state']} touches={res2['touches']}")
    assert res2["state"] in ("CANDIDATE","CONFIRMED"), f"Expected CANDIDATE/CONFIRMED got {res2['state']}"

if __name__=="__main__":
    tests=[test_fix5_slope_unified, test_fix6_rectangle_debiased, test_fix7_pivot_equal_highs, test_fix8_atr_zero_guard, test_fix9_trendline_fitting_on_independent]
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
    print(f"\nFIX_5-9: {ok}/{len(tests)} PASS")
