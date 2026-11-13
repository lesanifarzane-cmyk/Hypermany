"""
FIX_3: عرض هندسی پترن کنترل نمی‌شود
پیاده‌سازی: VIVA_11_Patterns_Mathematical_Design_v1_1.py : validate_no_intersection (L272-295), classify_pattern L440-450
قبل: فقط W_start/W_end و علامت dW چک می‌شد
بعد: برای هر x در [x_start,x_end] W(x)>0.18*ATR و W>0 و apex خارج پنجره
"""
import sys
sys.path.insert(0, "/home/user")
import engine_v1_1 as mod

def test_negative_width_rejected():
    up=mod.Line(m=0.0,b=5.0,pivots=[]); low=mod.Line(m=0.0,b=5.1,pivots=[])
    ok,reason=mod.validate_no_intersection(up,low,0,10,0.01)
    print(f"  Upper y=5.0 below Lower y=5.1 => W=-0.1 min_width=0.0018")
    print(f"  ok={ok} reason={reason}")
    assert not ok, "Negative width should be rejected"
    assert "WIDTH_NON_POSITIVE" in reason

def test_width_zero_at_interior_rejected():
    # lines cross inside window: up 6-0.02x, low 4+0.02x cross at 50, window 0-60 => cross inside => invalid
    up=mod.Line(m=-0.02,b=6.0,pivots=[]); low=mod.Line(m=0.02,b=4.0,pivots=[])
    ok,reason=mod.validate_no_intersection(up,low,0,60,0.01)
    print(f"  Up m=-0.02 b=6, Low m=0.02 b=4 => x_cross=50 inside [0,60]")
    print(f"  ok={ok} reason={reason}")
    assert not ok, "Cross inside window should be rejected"

def test_converging_apex_outside_valid():
    up=mod.Line(m=-0.01,b=6.0,pivots=[]); low=mod.Line(m=0.01,b=4.0,pivots=[])
    ok,reason=mod.validate_no_intersection(up,low,0,50,0.01)
    x_cross=(4.0-6.0)/(-0.02) # 100
    print(f"  x_cross={x_cross} outside [0,50] (future) => should be valid")
    print(f"  ok={ok}")
    assert ok, f"Should be valid, reason={reason}"

def test_diverging_apex_behind_valid():
    up=mod.Line(m=0.01,b=5.0,pivots=[]); low=mod.Line(m=0.005,b=4.0,pivots=[])
    # dW=0.005 >0 diverging, x_cross = (4-5)/0.005 = -200 behind
    ok,reason=mod.validate_no_intersection(up,low,10,50,0.01)
    x_cross=(4-5)/0.005
    print(f"  Diverging x_cross={x_cross} behind [10,50] => valid")
    print(f"  ok={ok}")
    assert ok

def test_classify_rejects_negative_width_pattern():
    # Create pivots that produce crossing lines but would previously be classified as triangle
    # Up descending, low ascending but they cross: up 5.8->5.4, low 5.5->5.9 cross at ~20
    up=[mod.Pivot(x=5,y_log=5.8,price=0,kind="PH"), mod.Pivot(x=15,y_log=5.6,price=0,kind="PH"), mod.Pivot(x=25,y_log=5.4,price=0,kind="PH")]
    low=[mod.Pivot(x=5,y_log=5.5,price=0,kind="PL"), mod.Pivot(x=15,y_log=5.7,price=0,kind="PL"), mod.Pivot(x=25,y_log=5.9,price=0,kind="PL")]
    o=[5.6]*40; h=[5.9]*40; l=[5.4]*40; c=[5.6]*40; atr=[0.012]*40
    g=mod.classify_pattern(up, low, o,h,l,c, atr, "1h")
    print(f"  Crossing up/down => pattern={g.pattern_type} state={g.current_state} reason={g.invalidation_reason}")
    # Should be INVALIDATED due to width
    assert g.current_state=="INVALIDATED" or g.pattern_type=="NONE", f"Crossing pattern should be invalidated, got {g.current_state} {g.pattern_type}"

def test_parallel_narrow_width_rejected():
    # Parallel but width very small (<0.18*ATR) => should be rejected
    up=[mod.Pivot(x=5,y_log=5.6001,price=0,kind="PH"), mod.Pivot(x=15,y_log=5.6002,price=0,kind="PH"), mod.Pivot(x=25,y_log=5.6003,price=0,kind="PH")]
    low=[mod.Pivot(x=8,y_log=5.5999,price=0,kind="PL"), mod.Pivot(x=18,y_log=5.6000,price=0,kind="PL"), mod.Pivot(x=28,y_log=5.6001,price=0,kind="PL")]
    o=[5.6]*40; h=[5.61]*40; l=[5.59]*40; c=[5.6]*40; atr=[0.012]*40  # min_width=0.00216, actual W~0.0002 < min
    g=mod.classify_pattern(up, low, o,h,l,c, atr, "1h")
    print(f"  Narrow parallel W~0.0002 <0.00216 => state={g.current_state} reason={g.invalidation_reason}")
    assert g.current_state=="INVALIDATED", "Too narrow width should be invalidated"

if __name__=="__main__":
    tests=[test_negative_width_rejected, test_width_zero_at_interior_rejected, test_converging_apex_outside_valid, test_diverging_apex_behind_valid, test_classify_rejects_negative_width_pattern, test_parallel_narrow_width_rejected]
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
    print(f"\nFIX_3: {ok}/{len(tests)} PASS")
