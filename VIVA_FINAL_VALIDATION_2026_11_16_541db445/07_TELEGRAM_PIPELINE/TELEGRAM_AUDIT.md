# Telegram Pipeline Audit
- Chart before text: _post_chart_then_text with require_chart=True on 4 critical paths (7915 TF-channel, 8307 execution, 8446 approach, 8660 confirmed) - PASS
- If chart fails, trading alert not sent: require_chart=True returns 0,0 and caller aborts (7915,8307 checks) - PASS
- Text-only allowed: VIVA_SIGNALS mirror TP/SL, exit warnings, generic traps correctly use require_chart=False - PASS (9 paths intentionally text-only)
- Duplicate alert: _same_alert_lineage with _market_lane + _alert_is_pinwall isolation - PASS
- Single image per ID: _chart_cache_key with signal_id+frame+mode prevents duplicate render - PASS (cache_key L5380+)
- Spot/Perp separate: _market_lane SPOT vs UNKNOWN/PERP check - PASS
- No real message sent - DRY RUN only - PASS
