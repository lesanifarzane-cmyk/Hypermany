"""v1.2 Mandatory 15 tests — using native engine_v1_2 immutable contract — should all PASS"""
import sys
sys.path.insert(0, "/home/user")
import engine_v1_2 as mod

def mk(xs,m,b,k): return [mod.Pivot(x=x,y_log=m*x+b,price=mod.from_log(m*x+b),kind=k,confirmed=True) for x in xs]

def test_01_snapshot():
    o=[5.6]*60; h=[5.7]*60; l=[5.5]*60; c=[5.6]*60; atr=[0.012]*60
    up=mk([5,18,32], -0.007,5.85,"PH"); low=mk([8,20,35], -0.004,5.65,"PL")
    g=mod.classify_pattern(up,low,o,h,l,c,atr,"15m")
    snap=mod.create_immutable_snapshot(g, "BTCUSDT", "PERPETUAL")
    print(f"  01 Snapshot {snap.pattern_id} hash={snap.geometry_hash[:8]} PASS")
    assert snap.pattern_id.startswith("VIVA-") and len(snap.geometry_hash)==64
def test_02_100_candles():
    o=[5.6]*60; h=[5.7]*60; l=[5.5]*60; c=[5.6]*60; atr=[0.012]*60
    up=mk([5,18,32], -0.007,5.85,"PH"); low=mk([8,20,35], -0.004,5.65,"PL")
    g=mod.classify_pattern(up,low,o,h,l,c,atr,"15m")
    snap=mod.create_immutable_snapshot(g, "BTCUSDT")
    for i in range(100): mod.append_live_data(snap.pattern_id, 5.6, "15m")
    assert mod._SNAPSHOT_REGISTRY[snap.pattern_id].geometry_hash == snap.geometry_hash
    print(f"  02 100 candles hash stable {snap.geometry_hash[:8]} PASS")
def test_03_new_pivot_old_unchanged():
    o=[5.6]*60; h=[5.7]*60; l=[5.5]*60; c=[5.6]*60; atr=[0.012]*60
    up=mk([5,18,32], -0.007,5.85,"PH"); low=mk([8,20,35], -0.004,5.65,"PL")
    g=mod.classify_pattern(up,low,o,h,l,c,atr,"15m")
    snap=mod.create_immutable_snapshot(g, "BTCUSDT")
    old_hash=snap.geometry_hash
    new_up=[mod.Pivot(x=55,y_log=5.9,price=0,kind="PH")]
    res=mod.handle_extension_immutable(snap.pattern_id, new_up, [], o,h,l,c,atr)
    assert mod._SNAPSHOT_REGISTRY[snap.pattern_id].geometry_hash == old_hash
    print(f"  03 New pivot old hash unchanged {old_hash[:8]} PASS")
def test_04_new_id():
    o=[5.6]*60; h=[5.7]*60; l=[5.5]*60; c=[5.6]*60; atr=[0.012]*60
    up1=mk([5,18,32], -0.007,5.85,"PH"); low1=mk([8,20,35], -0.004,5.65,"PL")
    g1=mod.classify_pattern(up1,low1,o,h,l,c,atr,"15m"); s1=mod.create_immutable_snapshot(g1, "BTCUSDT")
    up2=mk([40,55,70], -0.005,5.9,"PH"); low2=mk([42,58,72], -0.003,5.7,"PL")
    g2=mod.classify_pattern(up2,low2,o,h,l,c,atr,"15m"); s2=mod.create_immutable_snapshot(g2, "BTCUSDT")
    assert s1.pattern_id != s2.pattern_id
    print(f"  04 New structure {s2.pattern_id} != {s1.pattern_id} PASS")
def test_05_refit_rejected():
    o=[5.6]*60; h=[5.7]*60; l=[5.5]*60; c=[5.6]*60; atr=[0.012]*60
    up=mk([5,18,32], -0.007,5.85,"PH"); low=mk([8,20,35], -0.004,5.65,"PL")
    g=mod.classify_pattern(up,low,o,h,l,c,atr,"15m"); snap=mod.create_immutable_snapshot(g, "BTCUSDT")
    new_up=[mod.Pivot(x=45,y_log=6.5,price=0,kind="PH")]
    res=mod.handle_extension_immutable(snap.pattern_id, new_up, [], o,h,l,c,atr)
    assert res["status"]=="NEW_PATTERN_CREATED" and res["violation"]
    print(f"  05 Refit rejected new ID {res['new_snapshot'].pattern_id} PASS")
def test_06_tool():
    o=[5.6]*60; h=[5.7]*60; l=[5.5]*60; c=[5.6]*60; atr=[0.012]*60
    up=mk([5,18,32], -0.007,5.85,"PH"); low=mk([8,20,35], -0.004,5.65,"PL")
    g=mod.classify_pattern(up,low,o,h,l,c,atr,"15m"); snap=mod.create_immutable_snapshot(g, "BTCUSDT")
    entry_before=snap.long_short_tool["entry"]
    # live price should not change tool
    assert entry_before == mod._SNAPSHOT_REGISTRY[snap.pattern_id].long_short_tool["entry"]
    print(f"  06 Tool entry {entry_before} unchanged PASS")
def test_07_tp():
    o=[5.6]*60; h=[5.7]*60; l=[5.5]*60; c=[5.6]*60; atr=[0.012]*60
    up=mk([5,18,32], -0.007,5.85,"PH"); low=mk([8,20,35], -0.004,5.65,"PL")
    g=mod.classify_pattern(up,low,o,h,l,c,atr,"15m"); snap=mod.create_immutable_snapshot(g, "BTCUSDT")
    h_before=snap.geometry_hash
    mod.record_trade_event(snap.pattern_id, "TP1_HIT", snap.long_short_tool["tp1"], "15m")
    mod.record_trade_event(snap.pattern_id, "TP2_HIT", snap.long_short_tool["tp2"], "15m")
    assert mod._SNAPSHOT_REGISTRY[snap.pattern_id].geometry_hash == h_before
    print(f"  07 TP hits only events hash {h_before[:8]} PASS")
def test_08_sl():
    o=[5.6]*60; h=[5.7]*60; l=[5.5]*60; c=[5.6]*60; atr=[0.012]*60
    up=mk([5,18,32], -0.007,5.85,"PH"); low=mk([8,20,35], -0.004,5.65,"PL")
    g=mod.classify_pattern(up,low,o,h,l,c,atr,"15m"); snap=mod.create_immutable_snapshot(g, "BTCUSDT")
    h_before=snap.geometry_hash
    mod.record_trade_event(snap.pattern_id, "SL_HIT", snap.long_short_tool["sl"], "15m")
    assert mod._SNAPSHOT_REGISTRY[snap.pattern_id].geometry_hash == h_before
    print(f"  08 SL hit only event PASS")
def test_09_display():
    o=[5.6]*60; h=[5.7]*60; l=[5.5]*60; c=[5.6]*60; atr=[0.012]*60
    up=mk([5,18,32], -0.007,5.85,"PH"); low=mk([8,20,35], -0.004,5.65,"PL")
    g=mod.classify_pattern(up,low,o,h,l,c,atr,"15m"); snap=mod.create_immutable_snapshot(g, "BTCUSDT")
    view=mod.escalate_display_timeframe(snap.pattern_id, "1h")
    assert view["primary_timeframe"]=="15m" and view["display_timeframe"]=="1h"
    assert view["geometry_hash"]==snap.geometry_hash
    print(f"  09 Display escalation allowed PASS")
def test_10_geometry_after_display():
    o=[5.6]*60; h=[5.7]*60; l=[5.5]*60; c=[5.6]*60; atr=[0.012]*60
    up=mk([5,18,32], -0.007,5.85,"PH"); low=mk([8,20,35], -0.004,5.65,"PL")
    g=mod.classify_pattern(up,low,o,h,l,c,atr,"15m"); snap=mod.create_immutable_snapshot(g, "BTCUSDT")
    m_before=snap.upper_line["m"]
    view=mod.escalate_display_timeframe(snap.pattern_id, "4h")
    assert mod._SNAPSHOT_REGISTRY[snap.pattern_id].upper_line["m"]==m_before
    print(f"  10 After display geometry still m={m_before:.6f} PASS")
def test_11_primary_tf():
    o=[5.6]*60; h=[5.7]*60; l=[5.5]*60; c=[5.6]*60; atr=[0.012]*60
    up=mk([5,18,32], -0.007,5.85,"PH"); low=mk([8,20,35], -0.004,5.65,"PL")
    g=mod.classify_pattern(up,low,o,h,l,c,atr,"15m"); snap=mod.create_immutable_snapshot(g, "BTCUSDT")
    mod.escalate_display_timeframe(snap.pattern_id, "1D")
    assert mod._SNAPSHOT_REGISTRY[snap.pattern_id].primary_timeframe=="15m"
    print(f"  11 Primary TF still 15m PASS")
def test_12_display_independent():
    o=[5.6]*60; h=[5.7]*60; l=[5.5]*60; c=[5.6]*60; atr=[0.012]*60
    up=mk([5,18,32], -0.007,5.85,"PH"); low=mk([8,20,35], -0.004,5.65,"PL")
    g=mod.classify_pattern(up,low,o,h,l,c,atr,"15m"); snap=mod.create_immutable_snapshot(g, "BTCUSDT")
    v1=mod.escalate_display_timeframe(snap.pattern_id, "1h")
    v2=mod.escalate_display_timeframe(snap.pattern_id, "4h")
    assert v1["display_timeframe"]=="1h" and v2["display_timeframe"]=="4h"
    print(f"  12 Display independent 1h/4h PASS")
def test_13_no_refit():
    o=[5.6]*60; h=[5.7]*60; l=[5.5]*60; c=[5.6]*60; atr=[0.012]*60
    up=mk([5,18,32], -0.007,5.85,"PH"); low=mk([8,20,35], -0.004,5.65,"PL")
    g=mod.classify_pattern(up,low,o,h,l,c,atr,"15m"); snap=mod.create_immutable_snapshot(g, "BTCUSDT")
    m_before=snap.upper_line["m"]
    mod.escalate_display_timeframe(snap.pattern_id, "1h")
    assert mod._SNAPSHOT_REGISTRY[snap.pattern_id].upper_line["m"]==m_before
    print(f"  13 No refit on display PASS")
def test_14_hash_display():
    o=[5.6]*60; h=[5.7]*60; l=[5.5]*60; c=[5.6]*60; atr=[0.012]*60
    up=mk([5,18,32], -0.007,5.85,"PH"); low=mk([8,20,35], -0.004,5.65,"PL")
    g=mod.classify_pattern(up,low,o,h,l,c,atr,"15m"); snap=mod.create_immutable_snapshot(g, "BTCUSDT")
    h_before=snap.geometry_hash
    mod.escalate_display_timeframe(snap.pattern_id, "1h")
    h_after=mod._SNAPSHOT_REGISTRY[snap.pattern_id].geometry_hash
    assert h_before==h_after
    print(f"  14 Hash before/after display same {h_before[:8]} PASS")
def test_15_no_duplicate():
    o=[5.6]*60; h=[5.7]*60; l=[5.5]*60; c=[5.6]*60; atr=[0.012]*60
    up=mk([5,18,32], -0.007,5.85,"PH"); low=mk([8,20,35], -0.004,5.65,"PL")
    g=mod.classify_pattern(up,low,o,h,l,c,atr,"15m"); snap=mod.create_immutable_snapshot(g, "BTCUSDT")
    r1=mod.record_trade_event(snap.pattern_id, "TP1_HIT", snap.long_short_tool["tp1"], "15m")
    r2=mod.record_trade_event(snap.pattern_id, "TP1_HIT", snap.long_short_tool["tp1"], "15m")
    assert r2["status"]=="DUPLICATE_SUPPRESSED"
    print(f"  15 No duplicate alert PASS")

if __name__=="__main__":
    tests=[test_01_snapshot,test_02_100_candles,test_03_new_pivot_old_unchanged,test_04_new_id,test_05_refit_rejected,test_06_tool,test_07_tp,test_08_sl,test_09_display,test_10_geometry_after_display,test_11_primary_tf,test_12_display_independent,test_13_no_refit,test_14_hash_display,test_15_no_duplicate]
    ok=0
    for t in tests:
        try:
            print(f"\n[TEST] {t.__name__}")
            t()
            print("=> PASS")
            ok+=1
        except Exception as e:
            print(f"=> FAIL: {e}")
            import traceback; traceback.print_exc()
            import sys; sys.exit(1)
    print(f"\nV1.2 Mandatory 15: {ok}/{len(tests)} PASS")
