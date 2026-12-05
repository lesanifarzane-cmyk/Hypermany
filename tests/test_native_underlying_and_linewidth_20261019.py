"""Regressions for native-underlying admission and one chart structure weight."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from analysis.models import SignalCandidate


def _candidate(symbol: str = "XALUSDT", *, market=None, status="EDUCATIONAL"):
    return SignalCandidate(
        signal_id=f"ELIG-{symbol}", symbol=symbol, style="SCALP",
        setup_code="TECHCLASSIC", setup_name="TechnoClassic",
        strategy_fa="test", direction="SHORT", score=10, status=status,
        entry_zone_bottom=99.0, entry_zone_top=101.0,
        planned_entry=100.0, sl=102.0, tp1=95.0, tp2=90.0,
        rr_tp1=2.5, rr_tp2=5.0, bias="BEARISH",
        trigger_timeframe="15m", mandatory_gates={"pattern_validated": True},
        market=dict(market or {}), metadata={},
        expires_at=(datetime.now(timezone.utc) + timedelta(hours=4)).isoformat(),
    )


def _xal_detail():
    return {
        "symbol": "XAL_USDT", "baseCoin": "XAL", "quoteCoin": "USDT",
        "displayNameEn": "XAL_USDT PERPETUAL",
        "conceptPlate": ["ob_trade_zone_commodities", "ob_trade_zone_metals"],
        "indexOrigin": ["OURBIT_FUTURE", "REAL-TIME US STOCK QUOTE2"],
    }


def test_xal_catalogue_metadata_is_noncrypto_even_if_its_base_collides():
    from data.universe import _asset_class

    assert _asset_class(_xal_detail()) == "METAL"


def test_xal_cannot_take_a_crypto_seat_even_if_whitelisted_by_symbol_collision():
    from data.universe import compose_ourbit_priority

    rows = [{"symbol": "XALUSDT", "ourbit_rank": 1,
             "last_price": 2780.0, "turnover24h": 10**12}]
    details = {"XALUSDT": _xal_detail()}
    native_bases = {"XAL"}  # explicit venue taxonomy must still win
    for index in range(110):
        symbol = f"C{index:03d}USDT"
        rows.append({"symbol": symbol, "ourbit_rank": index + 2,
                     "last_price": 1.0, "turnover24h": 10**9 - index})
        details[symbol] = {"symbol": symbol, "baseCoin": f"C{index:03d}",
                           "quoteCoin": "USDT"}
        native_bases.add(f"C{index:03d}")
    for symbol, base, plate in (
        ("XAUUSDT", "XAU", "ob_trade_zone_metals"),
        ("SILVERUSDT", "SILVER", "ob_trade_zone_metals"),
        ("BRENTOILUSDT", "BRENTOIL", "ob_trade_zone_energy"),
    ):
        rows.append({"symbol": symbol, "ourbit_rank": len(rows) + 1,
                     "last_price": 1.0, "turnover24h": 1.0})
        details[symbol] = {"symbol": symbol, "baseCoin": base,
                           "quoteCoin": "USDT", "conceptPlate": [plate]}

    selected = compose_ourbit_priority(
        rows, details, 100, native_crypto_bases=native_bases)
    assert len(selected) == 100
    assert "XALUSDT" not in {row["symbol"] for row in selected}
    cryptos = [row for row in selected if row["universe_role"] == "CRYPTO"]
    assert len(cryptos) == 97
    assert all(row["asset_class"] == "CRYPTO" for row in cryptos)
    assert all(row["native_crypto"] is True for row in cryptos)
    assert all(row["eligibility_proof"] == "INDEPENDENT_CRYPTO_WHITELIST"
               for row in cryptos)


def test_unknown_contract_cannot_get_a_crypto_seat_without_independent_proof():
    from data.universe import compose_ourbit_priority

    rows = [{"symbol": "MYSTERYUSDT", "ourbit_rank": 1,
             "last_price": 1.0, "turnover24h": 1_000_000.0}]
    details = {"MYSTERYUSDT": {"symbol": "MYSTERY_USDT",
                                "baseCoin": "MYSTERY", "quoteCoin": "USDT"}}
    assert compose_ourbit_priority(rows, details, 100,
                                   native_crypto_bases=set()) == []


def test_new_native_coins_do_not_depend_on_a_truncated_marketcap_whitelist():
    from data.universe import compose_ourbit_priority

    origins = {
        "EVAA": ["BITGET", "MEXC", "GATEIO"],
        "PUMPFUN": ["BYBIT", "GATEIO", "KUCOIN"],
        "ACE": ["BINANCE"],
        "PORTAL": ["BITGET", "BYBIT", "BINANCE"],
        "LISTA": ["BITGET", "MEXC", "BINANCE"],
    }
    rows, details = [], {}
    for rank, (base, index_origins) in enumerate(origins.items(), start=1):
        symbol = f"{base}USDT"
        rows.append({"symbol": symbol, "ourbit_rank": rank,
                     "last_price": 1.0, "turnover24h": 1_000_000.0 - rank})
        details[symbol] = {
            "symbol": f"{base}_USDT", "baseCoin": base, "quoteCoin": "USDT",
            "indexOrigin": index_origins,
        }
    selected = compose_ourbit_priority(
        rows, details, 100, native_crypto_bases=set())
    assert {row["symbol"] for row in selected} == {row["symbol"] for row in rows}
    assert all(row["native_crypto"] is True for row in selected)
    assert all(row["eligibility_proof"] == "EXTERNAL_CRYPTO_EXCHANGE_INDEX"
               for row in selected)


def test_final_role_gate_blocks_the_historical_xal_facts_and_allows_exact_roles():
    from data.universe import universe_market_eligibility

    historical = {
        "venue": "OURBIT", "ourbit_rank": 96, "universe_seat": 96,
        "selection_source": "OURBIT_TURNOVER_FALLBACK",
        "asset_class": "CRYPTO", "universe_role": "CRYPTO",
        "native_crypto": False,
    }
    ok, reason = universe_market_eligibility("XALUSDT", historical)
    assert ok is False and reason == "NATIVE_CRYPTO_FALSE"

    assert universe_market_eligibility("BTCUSDT", {
        "asset_class": "CRYPTO", "universe_role": "CRYPTO",
        "native_crypto": True,
    })[0] is True
    forged = universe_market_eligibility("MYSTERYUSDT", {
        "asset_class": "CRYPTO", "universe_role": "CRYPTO",
        "native_crypto": True,
    })
    assert forged == (False, "NATIVE_CRYPTO_STAMP_UNVERIFIED")
    assert universe_market_eligibility("MYSTERYUSDT", {
        "asset_class": "CRYPTO", "universe_role": "CRYPTO",
        "native_crypto": True,
        "eligibility_schema": "OURBIT_NATIVE_ROLE_V1",
        "eligibility_proof": "INDEPENDENT_CRYPTO_WHITELIST",
    })[0] is True
    assert universe_market_eligibility("XAUUSDT", {
        "asset_class": "METAL", "universe_role": "GOLD",
        "native_crypto": False,
    })[0] is True
    assert universe_market_eligibility("XAUUSDT", {
        "asset_class": "CRYPTO", "universe_role": "CRYPTO",
        "native_crypto": True,
    })[0] is False


def test_publication_and_confirmed_persistence_block_xal_before_side_effects():
    import bot.messages_v7 as messages
    from database.repository_v7 import save_confirmed_signal

    candidate = _candidate(market={
        "venue": "OURBIT", "asset_class": "CRYPTO",
        "universe_role": "CRYPTO", "native_crypto": False,
    })
    assert messages._publication_score_gate(candidate, "alert") is False
    candidate.status = "CONFIRMED"
    candidate.confirmed_at = datetime.now(timezone.utc).isoformat()
    with pytest.raises(ValueError, match="Universe eligibility failed.*NATIVE_CRYPTO_FALSE"):
        save_confirmed_signal(candidate)


def test_monitor_retires_invalid_underlying_before_any_market_fetch(monkeypatch):
    import main

    candidate = _candidate(market={
        "venue": "OURBIT", "asset_class": "CRYPTO",
        "universe_role": "CRYPTO", "native_crypto": False,
    })
    persisted = []
    released = []
    monkeypatch.setattr(main, "_persist_candidate_transition",
                        lambda cand, fingerprints: persisted.append(cand.status) or True)
    monkeypatch.setattr(main, "cancel_staged_confirmation",
                        lambda sid: released.append(("staged", sid)))
    monkeypatch.setattr(main, "release_symbol_lock",
                        lambda symbol, sid: released.append((symbol, sid)))
    monkeypatch.setattr(main, "get_market_bundle",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("invalid underlying reached market fetch")))

    stats = main.monitor_candidates([candidate])
    assert stats["universe_retired"] == 1
    assert candidate.status == "CANCELLED"
    assert candidate.metadata["runtime_retired_reason"] == \
        "UNIVERSE_ELIGIBILITY_REJECTED"
    assert candidate.metadata["universe_eligibility_reason"] == \
        "NATIVE_CRYPTO_FALSE"
    assert persisted == ["CANCELLED"]
    assert released


def test_market_intelligence_reports_ourbit_candles_and_bybit_as_enrichment(monkeypatch):
    import analysis.market_intelligence as mi

    monkeypatch.setattr(mi, "_depth_snapshot", lambda symbol: {"status": "UNAVAILABLE"})
    monkeypatch.setattr(mi, "_oi_and_funding", lambda symbol: {})
    monkeypatch.setattr(mi, "_positioning", lambda symbol: {"status": "UNAVAILABLE"})
    monkeypatch.setattr(mi, "_onchain_context", lambda symbol: {"status": "UNAVAILABLE"})
    mi._CACHE.clear()
    bundle = SimpleNamespace(
        symbol="BTCUSDT", ticker={"venue": "OURBIT", "turnover24h": 1234.0})
    packet = mi.build_market_intelligence(bundle)
    assert packet["source"] == "OURBIT ticker + Bybit public enrichment"
    assert packet["sources"]["candles"] == "OURBIT_PRIMARY_BYBIT_FALLBACK"
    assert packet["sources"]["orderbook_oi_funding_positioning"] == \
        "BYBIT_PUBLIC_V5"
    assert packet["volume_24h_source"] == "OURBIT"



def test_setup_and_quality_renderer_share_width_while_restored_spot_keeps_optical_weights():
    from analysis.render_contract import STRUCTURE_LINE_WIDTH
    from bot.messages_v7 import _setup_pattern_line_style

    assert STRUCTURE_LINE_WIDTH == pytest.approx(2.20)
    for setup in ("PINVAL", "PINWALLQ", "ALBROX", "TLBREAK", "TECHCLASSIC"):
        assert _setup_pattern_line_style(setup, "HIGH", "#F23645")[1] == \
            STRUCTURE_LINE_WIDTH
        assert _setup_pattern_line_style(setup, "LOW", "#089981")[1] == \
            STRUCTURE_LINE_WIDTH

    setup_source = open("bot/messages_v7.py", encoding="utf-8").read()
    quality_source = open("analysis/spot_pattern_engine.py", encoding="utf-8").read()
    restored_spot_source = open("tools/render_spot_cryptocove.py",
                                encoding="utf-8").read()
    assert setup_source.count("linewidth=STRUCTURE_LINE_WIDTH") >= 15
    assert quality_source.count("linewidth=STRUCTURE_LINE_WIDTH") == 2
    for stale in (
        "linewidth=2.45 if _tl_target else 1.65",
        "linewidth=0.82 if _tl_target else 1.15",
        "linewidth=2.0 if _tl_target else 1.35",
        "linewidth=0.72 if _tl_target else 1.0",
    ):
        assert stale not in setup_source
    assert "linewidth=1.5, zorder=5" not in quality_source
    assert "linewidth=1.15," not in quality_source

    # The active Spot canvas is intentionally the pre-parallel renderer. Its
    # entry/opposite rails keep their calibrated optical hierarchy rather than
    # inheriting the later parallel renderer's uniform-width doctrine.
    assert "lw=STRUCTURE_LINE_WIDTH" not in restored_spot_source
    for restored in ("lw=2.55 if is_entry else 2.0",
                     "lw=0.82 if is_entry else 0.72",
                     "color=INK, lw=1.6", "color=INK, lw=0.75"):
        assert restored in restored_spot_source
