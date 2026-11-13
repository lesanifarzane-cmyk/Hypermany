"""
Helper for v1.2 immutable snapshot audit
Implements reference Snapshot creation as per spec, without modifying engine
"""
import hashlib, json, time, uuid

def compute_geometry_hash(pattern_id: str, upper_m: float, upper_b: float, lower_m: float, lower_b: float,
                          anchor_pivots: list, formation_start: int, confirmation_index: int,
                          pattern_type: str, primary_timeframe: str, symbol: str) -> str:
    """Hash فقط از فیلدهای قطعی تغییرناپذیر — اطلاعات زنده قیمت نباید hash را تغییر دهد"""
    payload = {
        "pattern_id": pattern_id,
        "pattern_type": pattern_type,
        "primary_timeframe": primary_timeframe,
        "symbol": symbol,
        "formation_start": formation_start,
        "confirmation_index": confirmation_index,
        "upper_m": round(upper_m, 8),
        "upper_b": round(upper_b, 8),
        "lower_m": round(lower_m, 8),
        "lower_b": round(lower_b, 8),
        "anchors": sorted([ (p.x, round(p.y_log,6)) for p in anchor_pivots ])
    }
    s = json.dumps(payload, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(s.encode()).hexdigest()

def compute_tool_hash(entry: float, tp1: float, tp2: float, tp3: float, sl: float,
                      upper_m: float, upper_b: float, lower_m: float, lower_b: float) -> str:
    payload = {
        "entry": round(entry, 6),
        "tp1": round(tp1,6), "tp2": round(tp2,6), "tp3": round(tp3,6), "sl": round(sl,6),
        "upper_m": round(upper_m,8), "upper_b": round(upper_b,8),
        "lower_m": round(lower_m,8), "lower_b": round(lower_b,8)
    }
    s = json.dumps(payload, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(s.encode()).hexdigest()[:16]

def create_snapshot_from_geometry(geom, symbol="BTCUSDT", market_type="PERPETUAL", setup="VIVA_PRO"):
    """
    Create immutable snapshot as per spec from v1.1 CanonicalGeometry
    This is REFERENCE implementation for audit — v1.1 itself does NOT have this
    """
    pattern_id = f"VIVA-{geom.pattern_type}-{geom.timeframe}-{uuid.uuid4().hex[:8].upper()}"
    # Mock entry/tp/sl from geometry (derived, but should be immutable after)
    # Use width-based: entry at breakout level, tp1=0.5*W, etc
    if geom.upper_line and geom.lower_line:
        w = geom.width_metrics.get("W_current", 0.05)
        mid = (geom.upper_line.y_at(geom.confirmation_index) + geom.lower_line.y_at(geom.confirmation_index))/2
        entry = round(mid, 6)
        tp1 = round(entry + w*0.5, 6)
        tp2 = round(entry + w*1.0, 6)
        tp3 = round(entry + w*1.5, 6)
        sl = round(entry - w*0.5, 6)
        geometry_hash = compute_geometry_hash(pattern_id, geom.upper_line.m, geom.upper_line.b,
                                              geom.lower_line.m, geom.lower_line.b,
                                              geom.upper_anchor_pivots + geom.lower_anchor_pivots,
                                              geom.formation_start, geom.confirmation_index,
                                              geom.pattern_type, geom.timeframe, symbol)
        tool_hash = compute_tool_hash(entry, tp1, tp2, tp3, sl, geom.upper_line.m, geom.upper_line.b, geom.lower_line.m, geom.lower_line.b)
    else:
        entry=tp1=tp2=tp3=sl=0
        geometry_hash="no-geometry"
        tool_hash="no-tool"

    snapshot = {
        "pattern_id": pattern_id,
        "symbol": symbol,
        "market_type": market_type,
        "setup": setup,
        "pattern_type": geom.pattern_type,
        "primary_timeframe": geom.timeframe,
        "geometry_version": "1.0",
        "source_snapshot_id": None,
        "formation_start": geom.formation_start,
        "confirmation_index": geom.confirmation_index,
        "upper_line": {"m": geom.upper_line.m if geom.upper_line else None, "b": geom.upper_line.b if geom.upper_line else None},
        "lower_line": {"m": geom.lower_line.m if geom.lower_line else None, "b": geom.lower_line.b if geom.lower_line else None},
        "anchor_pivots": [(p.x, p.y_log, p.kind) for p in (geom.upper_anchor_pivots+geom.lower_anchor_pivots)],
        "original_geometry": {"upper_m": geom.upper_line.m if geom.upper_line else None, "lower_m": geom.lower_line.m if geom.lower_line else None},
        "long_short_tool": {"entry": entry, "tp1": tp1, "tp2": tp2, "tp3": tp3, "sl": sl, "x": geom.confirmation_index, "width": w if geom.upper_line else 0},
        "creation_timestamp": int(time.time()),
        "initial_alert_timestamp": int(time.time()),
        "geometry_hash": geometry_hash,
        "tool_hash": tool_hash,
        # Live data separate
        "live_market_data": [],
        "trade_event_history": []
    }
    return snapshot

def verify_immutability(snapshot_before: dict, geometry_after, check_tool=True):
    """
    Compare hash before vs after
    Returns (is_violation, reason)
    """
    # Recompute hash from after geometry but KEEP same pattern_id
    if geometry_after.upper_line and geometry_after.lower_line:
        new_hash = compute_geometry_hash(snapshot_before["pattern_id"],
                                         geometry_after.upper_line.m, geometry_after.upper_line.b,
                                         geometry_after.lower_line.m, geometry_after.lower_line.b,
                                         geometry_after.upper_anchor_pivots + geometry_after.lower_anchor_pivots,
                                         geometry_after.formation_start, geometry_after.confirmation_index,
                                         geometry_after.pattern_type, geometry_after.timeframe,
                                         snapshot_before["symbol"])
        if new_hash != snapshot_before["geometry_hash"]:
            return True, f"GEOMETRY_HASH_MISMATCH: {snapshot_before['geometry_hash'][:8]} != {new_hash[:8]} (m/b or anchors changed)"
        if check_tool and geometry_after.upper_line:
            # Tool should also be immutable
            tool = snapshot_before["long_short_tool"]
            new_tool_hash = compute_tool_hash(tool["entry"], tool["tp1"], tool["tp2"], tool["tp3"], tool["sl"],
                                              geometry_after.upper_line.m, geometry_after.upper_line.b,
                                              geometry_after.lower_line.m, geometry_after.lower_line.b)
            if new_tool_hash != snapshot_before["tool_hash"]:
                return True, f"TOOL_HASH_MISMATCH: {snapshot_before['tool_hash']} != {new_tool_hash}"
    return False, ""
