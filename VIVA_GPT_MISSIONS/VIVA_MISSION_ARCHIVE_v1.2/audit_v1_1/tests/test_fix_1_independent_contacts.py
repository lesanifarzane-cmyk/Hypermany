"""
FIX_1: تماس‌های مستقل واقعاً کنترل نمی‌شوند
پیاده‌سازی: VIVA_11_Patterns_Mathematical_Design_v1_1.py : filter_independent_pivots (L140-180), classify_pattern L407+, detect_touches L230
قبل: filter_independent_pivots اصلاً در classify_pattern فراخوانی نمی‌شد؛ detect_touches روی raw می‌شمرد؛ independent flag نادیده
بعد: filter_independent_pivots در ابتدای classify_pattern (L420-421) روی هر دو مرز اجرا، fitting و counting فقط روی survivors
"""
import sys, pathlib
sys.path.insert(0, "/home/user")
import engine_v1_1 as mod

def test_close_pivots_cluster_to_one():
    # 3 pivots با فاصله 2 بار (<5) => باید 1 مستقل
    pivs=[mod.Pivot(x=10,y_log=5.0,price=0,kind="PH"), mod.Pivot(x=12,y_log=5.001,price=0,kind="PH"), mod.Pivot(x=14,y_log=5.002,price=0,kind="PH")]
    atr=[0.01]*20
    filt=mod.filter_independent_pivots(pivs, atr, 20)
    print(f"  Input: 3 close pivots x=[10,12,14] (dx=2 <5)")
    print(f"  Output filtered len={len(filt)} x={[p.x for p in filt]} independent={[p.independent for p in filt]}")
    assert len(filt)==1, f"Expected 1 independent, got {len(filt)}"
    assert filt[0].independent==True

def test_spaced_pivots_remain_three():
    pivs=[mod.Pivot(x=5,y_log=5.0,price=0,kind="PH"), mod.Pivot(x=15,y_log=5.1,price=0,kind="PH"), mod.Pivot(x=25,y_log=5.2,price=0,kind="PH")]
    atr=[0.01]*30
    filt=mod.filter_independent_pivots(pivs, atr, 30)
    print(f"  Input: 3 spaced pivots x=[5,15,25] (dx=10 >=5)")
    print(f"  Output filtered len={len(filt)}")
    assert len(filt)==3

def test_flat_rectangle_not_clustered():
    # مستطیل: 3 هم‌قیمت با فاصله 10 بار => باید 3 مستقل (قبلاً با OR حذف می‌شد)
    pivs=[mod.Pivot(x=5,y_log=5.80025,price=0,kind="PH"), mod.Pivot(x=15,y_log=5.80075,price=0,kind="PH"), mod.Pivot(x=25,y_log=5.80125,price=0,kind="PH")]
    atr=[0.012]*40
    filt=mod.filter_independent_pivots(pivs, atr, 40)
    print(f"  Input: 3 flat pivots same level dx=10 y_diff=0.0005 (old OR would cluster)")
    print(f"  Output filtered len={len(filt)} (must be 3)")
    assert len(filt)==3, f"Flat rectangle incorrectly clustered to {len(filt)}"

def test_classify_uses_independent():
    # classify_pattern باید فقط independent را بشمارد
    up=[mod.Pivot(x=5,y_log=5.80,price=0,kind="PH"), mod.Pivot(x=6,y_log=5.801,price=0,kind="PH"), mod.Pivot(x=7,y_log=5.802,price=0,kind="PH")] # 3 close => 1 independent => should be FORMING not CANDIDATE
    low=[mod.Pivot(x=8,y_log=5.60,price=0,kind="PL"), mod.Pivot(x=18,y_log=5.61,price=0,kind="PL"), mod.Pivot(x=28,y_log=5.62,price=0,kind="PL")]
    o=[5.6]*40; h=[5.7]*40; l=[5.5]*40; c=[5.6]*40; atr=[0.012]*40
    g=mod.classify_pattern(up, low, o,h,l,c, atr, "1h")
    print(f"  Up close 3=>1 independent, Low 3 spaced=>3 independent")
    print(f"  Output: pattern={g.pattern_type} state={g.current_state} touches={g.independent_touch_events}")
    # Should be FORMING/INVALIDATED due to insufficient independent on upper
    assert g.independent_touch_events["upper"] <2 or g.current_state in ("FORMING","INVALIDATED"), "Close pivots incorrectly counted as independent"

if __name__=="__main__":
    tests=[test_close_pivots_cluster_to_one, test_spaced_pivots_remain_three, test_flat_rectangle_not_clustered, test_classify_uses_independent]
    ok=0
    for t in tests:
        try:
            print(f"\n[TEST] {t.__name__}")
            t()
            print("  => PASS")
            ok+=1
        except AssertionError as e:
            print(f"  => FAIL: {e}")
            sys.exit(1)
    print(f"\nFIX_1: {ok}/{len(tests)} PASS")
