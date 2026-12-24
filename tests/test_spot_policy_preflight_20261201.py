from __future__ import annotations

from types import SimpleNamespace


def _native_market():
    return {
        "venue": "OURBIT",
        "asset_class": "CRYPTO",
        "universe_role": "CRYPTO",
        "native_crypto": True,
        "eligibility_schema": "OURBIT_NATIVE_ROLE_V1",
        "eligibility_proof": "INDEPENDENT_CRYPTO_WHITELIST",
        "base": "NEWCOIN",
    }


def _warning_item():
    return {
        "symbol": "NEWCOINUSDT",
        "tf": "4h",
        "stage": "TOUCH",
        "side": "LOW",
        "close": 1.0,
        "edge": 0.99,
        "atr": 0.02,
        "pattern": "WEDGE_FALLING",
        "pattern_commands": [{
            "type": "WEDGE_FALLING",
            "shape": "converging",
            "spot_geometry_quality": 99.0,
            "lines": [
                {"side": "HIGH", "points": [
                    {"ts": "2026-11-01", "price": 1.2},
                    {"ts": "2026-11-20", "price": 1.1},
                ]},
                {"side": "LOW", "points": [
                    {"ts": "2026-11-02", "price": 0.8},
                    {"ts": "2026-11-19", "price": 0.9},
                ]},
            ],
        }],
        "spot_pattern_id": "geometry-newcoin",
        "market": _native_market(),
    }


def test_spot_watch_keeps_ourbit_native_facts_and_is_not_a_trade_doctrine_veto():
    from analysis.spot_engine import build_spot_alert_candidate
    from bot.messages_v7 import _publication_score_gate

    candidate = build_spot_alert_candidate(_warning_item())

    assert candidate.market == _native_market()
    assert candidate.status == "WATCH"
    assert candidate.direction == "SHORT"  # presentation only on lower edge
    assert candidate.metadata["spot_trade_direction"] == "LONG"
    # A lower-edge warning on a bullish falling wedge is useful protection,
    # but can never become a counter-doctrine trade. The WATCH card is allowed.
    assert _publication_score_gate(candidate, "spot_watch") is True
    # The exception is scoped to render-only WATCH state; changing the same
    # object into a trade restores the strict one-nature doctrine immediately.
    candidate.status = "CONFIRMED"
    assert _publication_score_gate(candidate, "spot_watch") is False


def test_confirmed_spot_candidate_carries_market_and_explicit_upper_break_edge():
    from analysis.spot_engine import build_spot_candidate

    item = _warning_item()
    item.update({
        "entry": 1.1,
        "sl": 1.0,
        "targets": [1.2, 1.3, 1.4],
        "broken_level": 1.08,
        "detected_at": "2026-12-01T00:00:00+00:00",
    })
    candidate = build_spot_candidate(item)

    assert candidate.market == _native_market()
    assert candidate.metadata["observed_break_edge"] == "HIGH"
    assert candidate.metadata["break_edge"] == "HIGH"


def test_domino_policy_preflight_runs_before_claim_render_or_snapshot(monkeypatch):
    import analysis.spot_engine as spot
    import bot.messages_v7 as messages
    import main

    calls = []
    monkeypatch.setattr(
        spot, "spot_chain_claim_stage",
        lambda *a, **k: calls.append("claim") or {"acquired": True},
    )
    monkeypatch.setattr(
        messages, "_publication_score_gate",
        lambda *a, **k: calls.append("policy") or False,
    )
    monkeypatch.setattr(
        messages, "_stage_chart",
        lambda *a, **k: calls.append("render") or (b"png", ""),
    )

    result = main._spot_publish_domino_alert_stage(
        _warning_item(), {}, "initial")

    assert result["reason"] == "POLICY_BLOCKED"
    assert calls == ["policy"]


def test_line_watch_persists_market_facts_for_realtime_warning(monkeypatch):
    import analysis.line_watch as line_watch
    import database.bot_kv as kv

    memory = {}
    monkeypatch.setattr(kv, "get_json", lambda key, default=None: memory.get(key, default))
    monkeypatch.setattr(kv, "set_json", lambda key, value: memory.__setitem__(key, value) or True)

    facts = _native_market()
    line_watch.upsert(
        "NEWCOINUSDT", "4h", 1.0, pattern="WEDGE_FALLING",
        geometry_id="geometry-newcoin", market_facts=facts)

    row = next(iter(memory["line_watch"].values()))
    assert row["market_facts"] == facts
    item = line_watch._lw_touch_item(row, 1.0, "WEDGE_FALLING", {})
    assert item["market"] == facts
