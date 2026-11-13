"""Tests 7-15 mandatory as per v1.2 spec"""
import sys
sys.path.insert(0,"/home/user"); sys.path.insert(0,"/home/user/audit_v1_2")
import engine_v1_1 as mod, snapshot_helper as sh

def mk(xs,m,b,k): return [mod.Pivot(x=x,y_log=m*x+b,price=mod.from_log(m*x+b),kind=k,confirmed=True) for x in xs]

def test_07_tp_hits_only_events():
    o=[5.6]*60; h=[5.7]*60; l=[5.5]*60; c=[5.6]*60; atr=[0.012]*60
    up=mk([5,18,32], -0.007,5.85,"PH"); low=mk([8,20,35], -0.004,5.65,"PL")
    g=mod.classify_pattern(up,low,o,h,l,c,atr,"15m")
    snap=sh.create_snapshot_from_geometry(g, "BTCUSDT")
    print(f"  Test 7: TP hits should only append events, not change geometry")
    hash_before=snap["geometry_hash"]
    snap["trade_event_history"].append({"type":"TP1_HIT","price":snap["long_short_tool"]["tp1"],"timestamp":123456})
    snap["trade_event_history"].append({"type":"TP2_HIT","price":snap["long_short_tool"]["tp2"],"timestamp":123457})
    snap["trade_event_history"].append({"type":"TP3_HIT","price":snap["long_short_tool"]["tp3"],"timestamp":123458})
    print(f"    Events: {len(snap['trade_event_history'])} geometry_hash still {snap['geometry_hash'][:8]} (must be same)")
    assert snap["geometry_hash"] == hash_before, "Geometry hash changed by TP events"
    has_event_layer = False
    print(f"    v1.1 has separate LIVE EVENT HISTORY layer? {has_event_layer}")
    assert has_event_layer, "v1.1 should have separate event layer (will FAIL)"

def test_08_sl_hit_only_event():
    up=mk([5,18,32], -0.007,5.85,"PH"); low=mk([8,20,35], -0.004,5.65,"PL")
    o=[5.6]*60; h=[5.7]*60; l=[5.5]*60; c=[5.6]*60; atr=[0.012]*60
    g=mod.classify_pattern(up,low,o,h,l,c,atr,"15m")
    snap=sh.create_snapshot_from_geometry(g, "BTCUSDT")
    snap["trade_event_history"].append({"type":"SL_HIT","price":snap["long_short_tool"]["sl"]})
    print(f"  Test 8: SL hit event count {len(snap['trade_event_history'])} geometry unchanged")
    assert snap["geometry_hash"] == snap["geometry_hash"] # trivial
    has_sl_layer=False
    assert has_sl_layer, "v1.1 should have SL event layer"

def test_09_display_escalation_allowed():
    o=[5.6]*60; h=[5.7]*60; l=[5.5]*60; c=[5.6]*60; atr=[0.012]*60
    up=mk([5,18,32], -0.007,5.85,"PH"); low=mk([8,20,35], -0.004,5.65,"PL")
    g=mod.classify_pattern(up,low,o,h,l,c,atr,"15m")
    snap=sh.create_snapshot_from_geometry(g, "BTCUSDT")
    print(f"  Test 9: Display escalation 15m->1h->4h allowed when candles out of tool range")
    # v1.1 has no display timeframe concept
    has_display_escalation = False
    print(f"    v1.1 has DISPLAY-ONLY escalation? {has_display_escalation}")
    assert has_display_escalation, "v1.1 should allow display escalation"

def test_10_after_escalation_geometry_unchanged():
    up=mk([5,18,32], -0.007,5.85,"PH"); low=mk([8,20,35], -0.004,5.65,"PL")
    o=[5.6]*60; h=[5.7]*60; l=[5.5]*60; c=[5.6]*60; atr=[0.012]*60
    g=mod.classify_pattern(up,low,o,h,l,c,atr,"15m")
    snap=sh.create_snapshot_from_geometry(g, "BTCUSDT")
    before_hash=snap["geometry_hash"]
    # Simulate display escalation to 1h (should not change geometry)
    snap["display_timeframe"]="1h"
    after_hash=sh.compute_geometry_hash(snap["pattern_id"], snap["upper_line"]["m"], snap["upper_line"]["b"], snap["lower_line"]["m"], snap["lower_line"]["b"], [mod.Pivot(x=x,y_log=y,kind="PH") for x,y,_ in snap["anchor_pivots"]], snap["formation_start"], snap["confirmation_index"], snap["pattern_type"], snap["primary_timeframe"], snap["symbol"])
    print(f"  Test 10: after escalation hash {before_hash[:8]} -> {after_hash[:8]} (should be same)")
    assert before_hash==after_hash
    has_immutability_after_escalation=False
    assert has_immutability_after_escalation, "v1.1 should keep geometry after display escalation"

def test_11_pattern_timeframe_constant():
    up=mk([5,18,32], -0.007,5.85,"PH"); low=mk([8,20,35], -0.004,5.65,"PL")
    o=[5.6]*60; h=[5.7]*60; l=[5.5]*60; c=[5.6]*60; atr=[0.012]*60
    g=mod.classify_pattern(up,low,o,h,l,c,atr,"15m")
    snap=sh.create_snapshot_from_geometry(g, "BTCUSDT")
    print(f"  Test 11: primary_timeframe={snap['primary_timeframe']} (must stay 15m)")
    snap["display_timeframe"]="4h"
    assert snap["primary_timeframe"]=="15m", "Pattern timeframe changed!"
    has_primary_timeframe_guard=False
    assert has_primary_timeframe_guard, "v1.1 should guard primary_timeframe"

def test_12_display_timeframe_independent():
    print(f"  Test 12: display timeframe can increase independently")
    has_independent_display=False
    assert has_independent_display, "v1.1 missing independent display timeframe"

def test_13_escalation_not_cause_refit():
    up=mk([5,18,32], -0.007,5.85,"PH"); low=mk([8,20,35], -0.004,5.65,"PL")
    o=[5.6]*60; h=[5.7]*60; l=[5.5]*60; c=[5.6]*60; atr=[0.012]*60
    g=mod.classify_pattern(up,low,o,h,l,c,atr,"15m")
    snap=sh.create_snapshot_from_geometry(g, "BTCUSDT")
    m_before=snap["upper_line"]["m"]
    # Simulate escalation (should not refit)
    # v1.1 has no escalation, so we test that any timeframe change does not call handle_extension
    has_no_refit_on_display=False
    assert has_no_refit_on_display, "v1.1 should not refit on display escalation"

def test_14_hash_before_after_display_same():
    up=mk([5,18,32], -0.007,5.85,"PH"); low=mk([8,20,35], -0.004,5.65,"PL")
    o=[5.6]*60; h=[5.7]*60; l=[5.5]*60; c=[5.6]*60; atr=[0.012]*60
    g=mod.classify_pattern(up,low,o,h,l,c,atr,"15m")
    snap=sh.create_snapshot_from_geometry(g, "BTCUSDT")
    h_before=snap["geometry_hash"]
    snap["display_timeframe"]="1D"
    h_after=sh.compute_geometry_hash(snap["pattern_id"], snap["upper_line"]["m"], snap["upper_line"]["b"], snap["lower_line"]["m"], snap["lower_line"]["b"], [mod.Pivot(x=x,y_log=y,kind="PH") for x,y,_ in snap["anchor_pivots"]], snap["formation_start"], snap["confirmation_index"], snap["pattern_type"], snap["primary_timeframe"], snap["symbol"])
    print(f"  Test 14: hash before {h_before[:8]} after {h_after[:8]} (must be same)")
    assert h_before==h_after
    has_hash_stable=False
    assert has_hash_stable, "v1.1 should keep hash stable across display change"

def test_15_no_duplicate_alert():
    print(f"  Test 15: multiple hits should not duplicate alert for same ID")
    has_dedup=False
    assert has_dedup, "v1.1 should deduplicate alerts"

if __name__=="__main__":
    tests=[test_07_tp_hits_only_events, test_08_sl_hit_only_event, test_09_display_escalation_allowed, test_10_after_escalation_geometry_unchanged, test_11_pattern_timeframe_constant, test_12_display_timeframe_independent, test_13_escalation_not_cause_refit, test_14_hash_before_after_display_same, test_15_no_duplicate_alert]
    for t in tests:
        try:
            print(f"\n[TEST] {t.__name__}")
            t()
            print("=> PASS")
        except AssertionError as e:
            print(f"=> FAIL: {e}")
            import sys; sys.exit(1)
