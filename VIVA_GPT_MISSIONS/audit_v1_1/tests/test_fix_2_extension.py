"""
FIX_2: منطق Extension ناقص
پیاده‌سازی: VIVA_11_Patterns_Mathematical_Design_v1_1.py : handle_extension (L585-605)
قبل: فقط new_upper_pivots/new_lower_pivots را می‌فرستاد => تاریخچه حذف می‌شد
بعد: union(existing anchors ∪ new) با dedup روی x
"""
import sys
sys.path.insert(0, "/home/user")
import engine_v1_1 as mod

def _make_pivs(xs,m,b,kind):
    return [mod.Pivot(x=x,y_log=m*x+b,price=mod.from_log(m*x+b),kind=kind,confirmed=True) for x in xs]

def test_merge_preserves_history():
    o=[5.6]*50; h=[5.7]*50; l=[5.5]*50; c=[5.6]*50; atr=[0.012]*50
    up=_make_pivs([5,18,32], -0.007, 5.85, "PH")
    low=_make_pivs([8,20,35], -0.004, 5.65, "PL")
    g0=mod.classify_pattern(up, low, o,h,l,c, atr, "1h")
    print(f"  Initial: up pivots={len(g0.upper_anchor_pivots)} x={[p.x for p in g0.upper_anchor_pivots]} state={g0.current_state}")
    assert g0.current_state=="CONFIRMED"
    # new pivot spaced
    new_x=43
    new_up=[mod.Pivot(x=new_x,y_log=g0.upper_line.y_at(new_x)+0.001,price=0,kind="PH")]
    g1=mod.handle_extension(g0, new_up, [], o,h,l,c, atr)
    print(f"  After extension new_x={new_x}: total up={len(g1.upper_anchor_pivots)} x={[p.x for p in g1.upper_anchor_pivots]}")
    print(f"  Expected 4 (3 old +1 new)")
    assert len(g1.upper_anchor_pivots)==4, f"Expected 4, got {len(g1.upper_anchor_pivots)}"
    # Check history preserved: x=5 should still exist
    assert any(p.x==5 for p in g1.upper_anchor_pivots), "History lost: x=5 missing"

def test_extension_cluster_not_duplicate():
    o=[5.6]*50; h=[5.7]*50; l=[5.5]*50; c=[5.6]*50; atr=[0.012]*50
    up=_make_pivs([5,18,32], -0.007, 5.85, "PH")
    low=_make_pivs([8,20,35], -0.004, 5.65, "PL")
    g0=mod.classify_pattern(up, low, o,h,l,c, atr, "1h")
    # close pivot (dx=2) should be clustered, not added
    close_up=[mod.Pivot(x=34,y_log=g0.upper_line.y_at(34)+0.001,price=0,kind="PH")] # distance to 32 =2 <5
    g1=mod.handle_extension(g0, close_up, [], o,h,l,c, atr)
    print(f"  Close new_x=34 (dx=2 to x=32) => filtered total {len(g1.upper_anchor_pivots)} (should be 3, clustered)")
    assert len(g1.upper_anchor_pivots)==3, f"Close pivot should be clustered to 3, got {len(g1.upper_anchor_pivots)}"

def test_extension_overwrite_same_x():
    o=[5.6]*50; h=[5.7]*50; l=[5.5]*50; c=[5.6]*50; atr=[0.012]*50
    up=_make_pivs([5,18,32], -0.007, 5.85, "PH")
    low=_make_pivs([8,20,35], -0.004, 5.65, "PL")
    g0=mod.classify_pattern(up, low, o,h,l,c, atr, "1h")
    # new pivot with same x as old but different y (update)
    new_up_same=[mod.Pivot(x=18,y_log=5.90,price=0,kind="PH")]
    g1=mod.handle_extension(g0, new_up_same, [], o,h,l,c, atr)
    print(f"  Same x=18 update: y old={up[1].y_log:.4f} new=5.90")
    print(f"  Merged y at x=18 = {[p.y_log for p in g1.upper_anchor_pivots if p.x==18][0]:.4f}")
    assert len(g1.upper_anchor_pivots)==3, "Same x should not increase count"
    assert any(p.x==18 and abs(p.y_log-5.90)<1e-9 for p in g1.upper_anchor_pivots), "Same x not overwritten"

def test_downgrade_when_insufficient_after_refit():
    o=[5.6]*50; h=[5.7]*50; l=[5.5]*50; c=[5.6]*50; atr=[0.012]*50
    up=_make_pivs([5,18,32], -0.007, 5.85, "PH")
    low=_make_pivs([8,20,35], -0.004, 5.65, "PL")
    g0=mod.classify_pattern(up, low, o,h,l,c, atr, "1h")
    assert g0.current_state=="CONFIRMED"
    # Simulate refit where one side drops to insufficient: we create a far outlier that makes RMS invalid and width invalid => INVALIDATED
    far_up=[mod.Pivot(x=45,y_log=6.5,price=0,kind="PH")]
    g1=mod.handle_extension(g0, far_up, [], o,h,l,c, atr)
    print(f"  Far outlier extension => state={g1.current_state} reason={g1.invalidation_reason}")
    assert g1.current_state in ("CANDIDATE","INVALIDATED","FORMING"), "Should downgrade from CONFIRMED"
    assert "DOWNGRADED" in (g1.invalidation_reason or "") or g1.current_state=="INVALIDATED"

if __name__=="__main__":
    tests=[test_merge_preserves_history, test_extension_cluster_not_duplicate, test_extension_overwrite_same_x, test_downgrade_when_insufficient_after_refit]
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
    print(f"\nFIX_2: {ok}/{len(tests)} PASS")
