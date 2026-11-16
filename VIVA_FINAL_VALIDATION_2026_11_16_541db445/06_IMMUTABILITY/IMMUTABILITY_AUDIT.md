# Immutability Audit - 541db445
- Pattern ID: SHA1-based in spot_engine fingerprint, frozen zoom per signal_id - PASS
- Anchors: chart_zoom_frozen per metadata, frozen window belongs to ID not message kind - PASS (L5375 comment)
- Equations: engine_hash = sha1(m|b|tid) - renderer uses exact m/b - PASS
- Long/Short tool: Frozen per tool coordinates, size via _spot_box_target ceiling logic - PASS
- New candles: Only for confirmation/TP/SL, geometry never refits (fake-line fallback removed) - PASS
- No tracked file change observed in this validation - PASS
