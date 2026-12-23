"""Regressions for the 2026-11-20 Ourbit/runtime/publication audit repairs."""
from __future__ import annotations

from datetime import datetime, timezone


def test_ourbit_direct_2h_uses_only_native_1h_and_complete_utc_buckets(monkeypatch):
    import data.ourbit as ourbit

    calls = []
    times = [1_795_132_800 + 3600 * i for i in range(7)]  # 2026-11-20 00:00 UTC

    def fake_get(path, params=None):
        calls.append((path, dict(params or {})))
        assert params["interval"] == "Min60"
        return {
            "time": times,
            "open": [100 + i for i in range(7)],
            "high": [101 + i for i in range(7)],
            "low": [99 + i for i in range(7)],
            "close": [100.5 + i for i in range(7)],
            "vol": [10 + i for i in range(7)],
            "amount": [1000 + i for i in range(7)],
        }

    monkeypatch.setattr(ourbit, "_get", fake_get)
    closed = ourbit.get_ourbit_klines(
        "BTCUSDT", "2h", limit=10, closed_only=True, use_cache=False)
    assert closed is not None and len(closed) == 3
    assert list(closed["timestamp"].dt.hour) == [0, 2, 4]
    assert list(closed["open"]) == [100.0, 102.0, 104.0]
    assert list(closed["close"]) == [101.5, 103.5, 105.5]
    assert list(closed["volume"]) == [21.0, 25.0, 29.0]
    assert list(closed["turnover"]) == [2001.0, 2005.0, 2009.0]
    assert calls and all(call[1]["interval"] == "Min60" for call in calls)
    assert "Hour2" not in ourbit.TF_MAP.values()

    live = ourbit.get_ourbit_klines(
        "BTCUSDT", "2h", limit=10, closed_only=False, use_cache=False)
    assert live is not None and len(live) == 4
    assert int(live["timestamp"].iloc[-1].hour) == 6
    assert float(live["close"].iloc[-1]) == 106.5


def test_official_hot_contract_client_preserves_venue_order(monkeypatch):
    import data.ourbit as ourbit

    seen = []

    def fake_get(path, params=None):
        seen.append((path, params))
        return [
            {"symbol": "JCT_USDT", "baseCoin": "JCT", "quoteCoin": "USDT",
             "lastPrice": "0.123", "riseFallRate": "-0.017", "isHot": True},
            {"symbol": "NVDA_USDT", "baseCoin": "NVDA", "quoteCoin": "USDT",
             "lastPrice": "200", "riseFallRate": "0.02", "isHot": False},
        ]

    monkeypatch.setattr(ourbit, "_get", fake_get)
    rows = ourbit.get_ourbit_hot_contracts(100, use_cache=False)
    assert [row["symbol"] for row in rows] == ["JCTUSDT", "NVDAUSDT"]
    assert [row["trending_rank"] for row in rows] == [1, 2]
    assert round(rows[0]["price_change_24h"], 8) == -1.7
    assert seen == [("/api/v1/contract/hotContracts", {"limit": 100})]


def test_official_trending_precedes_turnover_fallback_without_tokenized_assets():
    from data.universe import compose_ourbit_priority

    rows = []
    details = {}
    for index in range(220):
        symbol = f"C{index:03d}USDT"
        rows.append({
            "symbol": symbol, "ourbit_rank": index + 1,
            "last_price": 10.0, "turnover24h": float(1_000_000 - index),
        })
        details[symbol] = {
            "symbol": f"C{index:03d}_USDT", "baseCoin": f"C{index:03d}",
            "quoteCoin": "USDT",
        }
    # JCT deliberately sits below the turnover top-100, as in the live audit.
    rows.insert(115, {
        "symbol": "JCTUSDT", "ourbit_rank": 116, "last_price": 0.1,
        "turnover24h": 7_611_967.6711,
    })
    for rank, item in enumerate(rows, start=1):
        item["ourbit_rank"] = rank
    details["JCTUSDT"] = {
        "symbol": "JCT_USDT", "baseCoin": "JCT", "quoteCoin": "USDT",
    }
    rows.insert(0, {
        "symbol": "NVDAUSDT", "ourbit_rank": 1, "last_price": 200.0,
        "turnover24h": 9_999_999_999.0,
    })
    details["NVDAUSDT"] = {
        "symbol": "NVDA_USDT", "baseCoin": "NVDA", "quoteCoin": "USDT",
        "conceptPlate": ["ob_trade_zone_stock"],
    }
    for rank, item in enumerate(rows, start=1):
        item["ourbit_rank"] = rank
        item["turnover_rank"] = rank

    hot = [{"symbol": "NVDAUSDT", "trending_rank": 1}]
    hot_symbols = [f"C{index:03d}USDT" for index in range(100, 199)]
    hot_symbols[24] = "JCTUSDT"  # official Hot rank 26 after NVDA
    hot.extend({"symbol": symbol, "trending_rank": rank}
               for rank, symbol in enumerate(hot_symbols, start=2))

    macros = {
        "XAUUSDT": ("XAU", ["ob_trade_zone_metals"]),
        "SILVERUSDT": ("SILVER", ["ob_trade_zone_metals"]),
        "BRENTOILUSDT": ("BRENTOIL", ["ob_trade_zone_energy"]),
    }
    for symbol, (base, plate) in macros.items():
        rows.append({"symbol": symbol, "ourbit_rank": len(rows) + 1,
                     "last_price": 10.0, "turnover24h": 1.0})
        details[symbol] = {"symbol": symbol, "baseCoin": base,
                           "quoteCoin": "USDT", "conceptPlate": plate}

    native_bases = {f"C{index:03d}" for index in range(220)} | {"JCT"}
    selected = compose_ourbit_priority(
        rows, details, 100, hot_rows=hot,
        native_crypto_bases=native_bases)
    selected_by_symbol = {item["symbol"]: item for item in selected}
    assert len(selected) == 100
    assert "JCTUSDT" in selected_by_symbol
    assert selected_by_symbol["JCTUSDT"]["trending_rank"] == 26
    assert selected_by_symbol["JCTUSDT"]["selection_lane"] == "HOT"
    assert selected_by_symbol["JCTUSDT"]["selection_source"] == "OURBIT_HOT_TRENDING"
    assert "NVDAUSDT" not in selected_by_symbol
    # There are already 99 eligible official-Hot cryptos, so turnover must not
    # displace any of the 97 owner-selected Trending seats.
    assert "C000USDT" not in selected_by_symbol
    assert all(item["selection_lane"] == "HOT"
               for item in selected if item["universe_role"] == "CRYPTO")
    roles = [item["universe_role"] for item in selected]
    assert roles.count("CRYPTO") == 97
    assert roles.count("GOLD") == roles.count("SILVER") == roles.count("OIL") == 1


def test_macro_seats_are_exact_and_never_use_gold_silver_or_oil_aliases():
    from data.universe import compose_ourbit_priority

    rows = []
    details = {}
    for index in range(110):
        symbol = f"C{index:03d}USDT"
        rows.append({"symbol": symbol, "ourbit_rank": index + 1,
                     "last_price": 1.0, "turnover24h": 1_000_000 - index})
        details[symbol] = {"symbol": symbol, "baseCoin": f"C{index:03d}",
                           "quoteCoin": "USDT"}
    macro_rows = (
        ("XAUTUSDT", "XAUT", ["ob_trade_zone_metals"]),
        ("PAXGUSDT", "PAXG", ["ob_trade_zone_metals"]),
        ("XAGUSDT", "XAG", ["ob_trade_zone_metals"]),
        ("OILUSDT", "OIL", ["ob_trade_zone_energy"]),
        ("XAUUSDT", "XAU", ["ob_trade_zone_metals"]),
        ("SILVERUSDT", "SILVER", ["ob_trade_zone_metals"]),
        ("BRENTOILUSDT", "BRENTOIL", ["ob_trade_zone_energy"]),
    )
    for symbol, base, plate in macro_rows:
        rows.append({"symbol": symbol, "ourbit_rank": len(rows) + 1,
                     "last_price": 1.0, "turnover24h": 1.0})
        details[symbol] = {"symbol": symbol, "baseCoin": base,
                           "quoteCoin": "USDT", "conceptPlate": plate}

    selected = compose_ourbit_priority(
        rows, details, 100, hot_rows=rows[:100],
        native_crypto_bases={f"C{index:03d}" for index in range(110)})
    symbols = {item["symbol"] for item in selected}
    assert {"XAUUSDT", "SILVERUSDT", "BRENTOILUSDT"} <= symbols
    assert not {"XAUTUSDT", "PAXGUSDT", "XAGUSDT", "OILUSDT"}.intersection(symbols)


def test_macro_alias_boundary_blocks_ready_confirmation_and_persistence():
    from types import SimpleNamespace
    import pytest
    import bot.messages_v7 as messages
    from data.universe import excluded_macro_alias
    from database.repository_v7 import save_confirmed_signal

    aliases = {
        "XAUTUSDT": "XAUUSDT", "PAXGUSDT": "XAUUSDT",
        "XAGUSDT": "SILVERUSDT", "WTIUSDT": "BRENTOILUSDT",
    }
    for alias, selected in aliases.items():
        assert excluded_macro_alias(alias) == selected
        subject = SimpleNamespace(symbol=alias, signal_id=f"ALIAS-{alias}")
        assert messages._publication_score_gate(subject, "confirmation") is False
        with pytest.raises(ValueError, match="Excluded macro alias"):
            save_confirmed_signal(subject)
    for selected in ("XAUUSDT", "SILVERUSDT", "BRENTOILUSDT"):
        assert excluded_macro_alias(selected) == ""


def test_protected_exit_state_is_setup_agnostic_and_updates_chart_stop(monkeypatch):
    import pytest
    import database.candidate_store as store
    import bot.messages_v7 as messages

    base = {
        "signal_id": "TRAIL-PRESENTATION-1", "symbol": "XAUUSDT",
        "event": "TRAIL_STOP", "direction": "SHORT", "style": "SWING",
        "trigger_timeframe": "30m", "entry": 3572.48,
        "original_sl": 3671.644125, "sl": 3544.0082142857145,
        "stop": 3544.0082142857145, "hit_index": 1,
        "trailing_used": True,
        "targets": [3530.7253333333333, 3488.9706666666666, 3447.216],
    }
    for setup in ("TECHCLASSIC", "ALBROX", "PINVAL", "PINWALLQ", "TLBREAK"):
        protected, shown, original = messages._lifecycle_stop_state(
            {**base, "source": setup})
        assert protected is True
        assert shown == pytest.approx(3544.0082142857145)
        assert original == pytest.approx(3671.644125)

    monkeypatch.setattr(store, "get_candidate", lambda _signal_id: None)
    candidate = messages._event_chart_candidate(base)
    assert candidate.sl == pytest.approx(3544.0082142857145)
    assert candidate.metadata["original_sl"] == pytest.approx(3671.644125)
    assert candidate.metadata["current_trailing_sl"] == pytest.approx(3544.0082142857145)


def test_all_protected_exit_cards_replace_first_stop_with_trailing_stop(monkeypatch):
    from types import SimpleNamespace
    import bot.messages_v7 as messages

    base = {
        "signal_id": "TRAIL-PRESENTATION-2", "public_code": "VIVA-TC-T1",
        "symbol": "XAUUSDT", "source": "TECHCLASSIC",
        "direction": "SHORT", "style": "SWING", "trigger_timeframe": "30m",
        "entry": 3572.48, "original_sl": 3671.644125,
        "sl": 3544.0082142857145, "stop": 3544.0082142857145,
        "live_price": 3544.0082142857145, "hit_index": 1,
        "trailing_used": True,
        "targets": [3530.7253333333333, 3488.9706666666666, 3447.216],
        "profit_usd": 9.0, "pnl": 1.0, "margin_roi_pct": 18.0,
        "realized_profit_usd": 9.0, "realized_margin_roi_pct": 18.0,
    }
    captured = []

    def post(owner, stage, role, chart, text, target, **kwargs):
        captured.append((stage, role, text))
        return 501, 502

    monkeypatch.setattr(messages, "_post_stage_chart_then_text", post)
    monkeypatch.setattr(messages, "_stage_file_id", lambda _sid, _stage, _event=None: "FILE-ID")
    monkeypatch.setattr(messages, "_stage_delivered", lambda *args, **kwargs: True)
    monkeypatch.setattr(messages, "_published_lifecycle_event", lambda _event: True)
    monkeypatch.setattr(messages, "_final_lifecycle_anchor", lambda _event: 400)
    monkeypatch.setattr(messages, "_ladder_reply_id", lambda _event, _kind: 400)
    monkeypatch.setattr(messages, "tf_channel_mark_hit", lambda *args, **kwargs: True)
    monkeypatch.setattr(messages, "_event_chart_candidate", lambda _event:
                        SimpleNamespace(metadata={}, planned_entry=3572.48,
                                        sl=3544.0082142857145))
    monkeypatch.setattr(messages, "_lifecycle_chart_frame", lambda *args, **kwargs: None)
    monkeypatch.setattr(messages, "CHAT_ID_EXECUTION", "-1001")
    monkeypatch.setattr(messages, "CHAT_ID_RESULTS", "-1002")
    monkeypatch.setattr(messages, "CHAT_ID_VIVA_SIGNALS", "")

    assert messages.send_stop_event_to_results({**base, "event": "TRAIL_STOP"}, 400) == 502
    closed = {**base, "event": "CLOSED", "result": "WIN"}
    assert messages.send_trade_result(closed) == 502
    assert messages.send_trade_close_event(closed) == 502
    assert messages.send_ladder_event({**base, "event": "TRAIL_STOP"}) == 502

    assert len(captured) == 4
    for _stage, _role, text in captured:
        assert "3,544.01" in text
        assert "3,671.64" not in text
        assert "First Stop" not in text
        assert "استاپ ابتدایی" not in text
        assert ("Trailing Stop" in text) or ("استاپ تریلینگ" in text)

    channel = messages._tf_channel_apply_mark(
        "⛔️ استاپ: <b>3671.64</b>", "trail_stop",
        "https://t.me/c/1/2", stop_price=3544.0082142857145)
    assert "🔒 استاپ تریلینگ:" in channel
    assert "3,544.01" in channel and "3671.64" not in channel


def _sqlite_publication_store(monkeypatch, tmp_path):
    monkeypatch.setenv("CANDIDATE_DB_BACKEND", "sqlite")
    monkeypatch.setenv("CANDIDATE_DB_PATH", str(tmp_path / "publication-reconcile.db"))
    from database.candidate_store import init_candidate_store
    from database.publication_state import clear_for_tests

    init_candidate_store()
    clear_for_tests()


def test_boot_reconciliation_adopts_only_complete_sending_receipts(monkeypatch, tmp_path):
    _sqlite_publication_store(monkeypatch, tmp_path)
    from database.publication_state import (
        claim_publication, mark_sending, mark_uncertain, record_partial,
        reconcile_orphaned_publications,
    )

    full = claim_publication("FULL", "final", "journal", "-1001")
    assert mark_sending(full)
    assert record_partial(full, photo_message_id=42182)
    assert record_partial(full, text_message_id=42183)

    partial = claim_publication("PARTIAL", "tp1", "execution", "-1002")
    assert mark_sending(partial)
    assert record_partial(partial, photo_message_id=127395)

    zero = claim_publication("ZERO", "tp1", "results", "-1003")
    assert mark_sending(zero)

    uncertain = claim_publication("UNCERTAIN", "tp2", "execution", "-1004")
    assert mark_sending(uncertain)
    assert mark_uncertain(uncertain, "photo send returned no receipt")

    report = reconcile_orphaned_publications()
    assert report == {
        "examined": 4, "adopted": 1, "quarantined": 3,
        "partial": 1, "zero": 1, "uncertain": 1, "raced": 0,
    }

    replay = claim_publication("FULL", "final", "journal", "-1001")
    assert replay.committed
    assert (replay.photo_message_id, replay.text_message_id) == (42182, 42183)
    for sid, stage, role, chat in (
        ("PARTIAL", "tp1", "execution", "-1002"),
        ("ZERO", "tp1", "results", "-1003"),
        ("UNCERTAIN", "tp2", "execution", "-1004"),
    ):
        blocked = claim_publication(sid, stage, role, chat, lease_seconds=0)
        assert blocked.outcome == "QUARANTINED"
        assert blocked.state == "QUARANTINED"
    assert reconcile_orphaned_publications()["examined"] == 0


def test_score10_admin_toggle_writes_canonical_railway_values(monkeypatch):
    import bot.commands as commands
    import bot.railway_control as railway

    writes = []
    messages = []
    monkeypatch.setattr(railway, "setup_toggle_available", lambda: True)
    monkeypatch.setattr(railway, "set_env_values",
                        lambda values: writes.append(dict(values)) or True)
    monkeypatch.setattr(commands, "send_message",
                        lambda text, chat_id, reply_markup=None:
                        messages.append((text, chat_id)) or {"ok": True})

    assert commands.handle_score10_toggle("42", True) is True
    assert writes[-1] == {
        "VIVA_SCORE10_WINDOW_ENABLED": "true",
        "VIVA_SCORE10_WINDOW_TZ": "Asia/Tehran",
        "VIVA_SCORE10_WINDOW_START_HOUR": "22",
        "VIVA_SCORE10_WINDOW_END_HOUR": "12",
    }
    assert commands.handle_score10_toggle("42", False) is True
    assert writes[-1] == {"VIVA_SCORE10_WINDOW_ENABLED": "false"}
    assert all(chat == "42" for _text, chat in messages)


def test_score10_effective_settings_are_sanitized_and_auditable(monkeypatch):
    from analysis.publication_policy import (
        score10_window_active, score10_window_settings,
    )

    monkeypatch.setenv("VIVA_SCORE10_WINDOW_ENABLED", "true")
    monkeypatch.setenv("VIVA_SCORE10_WINDOW_TZ", "Invalid/Zone")
    monkeypatch.setenv("VIVA_SCORE10_WINDOW_START_HOUR", "99")
    monkeypatch.setenv("VIVA_SCORE10_WINDOW_END_HOUR", "bad")
    instant = datetime(2026, 11, 20, 19, 0, tzinfo=timezone.utc)  # 22:30 Tehran
    cfg = score10_window_settings(instant)
    assert cfg["timezone"] == "Asia/Tehran"
    assert cfg["start_hour"] == 23
    assert cfg["end_hour"] == 12
    assert score10_window_active(instant) is False  # 22:30 is before sanitized 23:00


def test_runtime_audit_allowlist_includes_score_window_and_outbox_controls():
    source = open("ops/railway/ops.sh", encoding="utf-8").read()
    for key in (
        "VIVA_SCORE10_WINDOW_ENABLED", "VIVA_SCORE10_WINDOW_TZ",
        "VIVA_SCORE10_WINDOW_START_HOUR", "VIVA_SCORE10_WINDOW_END_HOUR",
        "OUTBOX_RETRY_MAX_ATTEMPTS", "DATA_PROVIDER",
    ):
        assert f'"{key}"' in source


def test_canonical_ladder_uses_structural_stop_and_minimum_2_5r_equal_thirds():
    import pytest
    from analysis.trade_management import build_ladder, ladder_final_reward_r

    ladder = build_ladder(
        100.0, 96.0, "LONG", {"tick_size": 0.01},
        final_target=108.0, trigger_tf="1h")
    # The structural proposal is only 2R.  TP3 is lifted to 2.5R and the full
    # price path—not the exit weights—is divided into three equal pieces.
    assert ladder["targets"] == pytest.approx([
        100.0 + 10.0 / 3.0, 100.0 + 20.0 / 3.0, 110.0])
    assert ladder["weights"] == [60.0, 20.0, 20.0]
    assert ladder["minimum_reward_applied"] is True
    assert ladder["final_reward_r"] == pytest.approx(2.5)
    assert ladder_final_reward_r(ladder) == pytest.approx(2.5)


def test_reward_gate_reads_frozen_prices_and_ignores_legacy_rr_scalars():
    from types import SimpleNamespace
    from analysis.publication_policy import minimum_reward_decision

    subject = SimpleNamespace(
        signal_id="REWARD-AUDIT-1", planned_entry=100.0, sl=96.0,
        rr_tp1=50.0, rr_tp2=99.0,
        metadata={
            "target_ladder": {"targets": [101.0, 102.0, 103.0]},
            "confirmed_snapshot": {
                "entry": 100.0, "sl": 96.0,
                "targets": [101.0, 102.0, 103.0],
            },
        },
    )
    blocked = minimum_reward_decision(subject, stage="confirmation")
    assert blocked.allowed is False
    assert blocked.reason == "FINAL_REWARD_BELOW_2_5R"
    assert blocked.reward_r == 0.75

    subject.metadata["confirmed_snapshot"]["targets"] = [103.333333, 106.666667, 110.0]
    allowed = minimum_reward_decision(subject, stage="confirmation")
    assert allowed.allowed is True and allowed.reward_r == 2.5


def test_png_encoder_preserves_true_colour_instead_of_indexed_palette():
    import io
    import numpy as np
    from PIL import Image
    from bot.messages_v7 import _encode_png

    rgb = np.zeros((32, 256, 3), dtype=np.uint8)
    rgb[:, :, 0] = np.arange(256, dtype=np.uint8)
    rgb[:, :, 1] = np.arange(255, -1, -1, dtype=np.uint8)
    rgb[:, :, 2] = 137
    source = io.BytesIO()
    Image.fromarray(rgb, mode="RGB").save(source, "PNG")
    encoded = _encode_png(source.getvalue())
    with Image.open(io.BytesIO(encoded)) as image:
        assert image.mode == "RGB"
        assert image.getbands() == ("R", "G", "B")


def test_stage_b_is_retired_and_performs_no_public_io(monkeypatch):
    from types import SimpleNamespace
    import bot.messages_v7 as messages

    candidate = SimpleNamespace(
        strategy_fa="شکست خط | کلوز معتبر", setup_code="TECHCLASSIC",
        score=10, symbol="SOLUSDT", style="SWING", direction="LONG",
        entry_zone_bottom=100.0, entry_zone_top=101.0, sl=98.0,
        ai_reason="", bias="BULLISH", dominant_session="LONDON",
        metadata={"public_code": "VIVA-TC-1"},
    )
    watch = messages._approaching_caption(candidate, 99.8, 0.2, stage="watch_a")
    assert "مرحله A" in watch and "مرحله B" not in watch

    def forbidden(*_args, **_kwargs):
        raise AssertionError("retired Stage B attempted public I/O")

    monkeypatch.setattr(messages, "generate_chart", forbidden)
    monkeypatch.setattr(messages, "send_message", forbidden)
    monkeypatch.setattr(messages, "_post_stage_chart_then_text", forbidden)
    assert messages.send_stage_b_ready(candidate, None, 100.4, 0.0) is False
    assert candidate.metadata["stage_b_retired"] is True

    source = open("bot/messages_v7.py", encoding="utf-8").read()
    stage_b = source[source.index("def send_stage_b_ready"):source.index(
        "def _latest_preconfirmation_anchor")]
    assert 'md["stage_b_retired"] = True' in stage_b
    assert "_post_stage_chart_then_text(" not in stage_b
    assert "generate_chart(" not in stage_b


def test_live_spot_renderer_has_one_hires_logo_and_no_footer_duplicate():
    source = open("tools/render_spot_cryptocove.py", encoding="utf-8").read()
    assert "_logo_img()" in source
    assert "vivasignals-logo@4x.png" in source
    assert "fig.add_axes([0.956, 0.006, 0.026, 0.046]" not in source


def _local_base_frame(direction="LONG"):
    import pandas as pd

    rows = []
    for i in range(30):
        centre = 100.0 + ((i % 2) - 0.5) * 0.08
        rows.append({
            "timestamp": pd.Timestamp("2026-11-21", tz="UTC") + pd.Timedelta(minutes=15 * i),
            "open": centre - 0.04, "high": centre + 0.16,
            "low": centre - 0.16, "close": centre + 0.04,
            "volume": 1000.0,
        })
    if direction == "LONG":
        rows[-1].update(open=100.05, high=102.25, low=99.95, close=102.0)
    else:
        rows[-1].update(open=99.95, high=100.05, low=97.75, close=98.0)
    return pd.DataFrame(rows)


def test_latest_local_base_is_the_canonical_stop_on_both_sides():
    import pytest
    from analysis.execution_integrity_r29 import local_base_stop

    long = local_base_stop(_local_base_frame("LONG"), "LONG", 102.0,
                           source_tf="15m")
    assert long["valid"] is True
    assert long["stop"] < long["bottom"] == long["boundary"] < 102.0
    assert long["buffer"] > 0
    assert long["impulse_index"] == 29

    short = local_base_stop(_local_base_frame("SHORT"), "SHORT", 98.0,
                            source_tf="15m")
    assert short["valid"] is True
    assert short["stop"] > short["top"] == short["boundary"] > 98.0
    assert short["buffer"] > 0
    assert short["impulse_index"] == 29
    assert long["bars"] >= 3 and short["bars"] >= 3
    assert long["source"] == short["source"] == "LATEST_CAUSAL_LOCAL_BASE_V2"
    assert long["stop"] == pytest.approx(long["bottom"] - long["buffer"])


def test_local_base_stop_overrides_legacy_percentage_cap_not_structure():
    from types import SimpleNamespace
    import pytest
    from analysis.execution_integrity_r29 import apply_local_base_stop
    from analysis.trade_management import apply_initial_stop_policy

    frame = _local_base_frame("LONG")
    # Force a base well beyond the old 15m 2% ceiling while keeping it compact.
    frame.loc[20:28, ["open", "high", "low", "close"]] -= 4.0
    frame.loc[29, ["open", "high", "low", "close"]] = [96.2, 102.2, 96.0, 102.0]
    candidate = SimpleNamespace(
        planned_entry=102.0, sl=100.0, direction="LONG",
        trigger_timeframe="15m", market={}, metadata={})
    result = apply_local_base_stop(candidate, frame, source_tf="15m")
    assert result["valid"] is True
    assert result["stop_distance_pct"] > 2.0
    before = candidate.sl
    apply_initial_stop_policy(candidate)
    assert candidate.sl == pytest.approx(before)
    assert candidate.sl < result["boundary"]
    assert candidate.metadata["stop_policy"] == "LATEST_LOCAL_BASE"
    assert candidate.metadata["stop_cap_overridden_for_local_base"] is True
    assert "stop_clamped" not in candidate.metadata


def test_spot_live_geometry_uses_buffered_local_base_for_the_2_5r_floor():
    import pytest
    from analysis.spot_engine import spot_risk_levels

    frame = _local_base_frame("LONG")
    plan = spot_risk_levels(
        close=102.0, upper=101.5, lower_vals=[99.0], atr=1.0,
        path_abs=2.0, swing_low=100.0, df_highs=[],
        base_frame=frame, source_tf="4h")
    assert plan["valid"] is True
    base = plan["local_base_stop"]
    assert plan["sl"] < base["boundary"]
    risk = 102.0 - plan["sl"]
    assert (plan["targets"][-1] - 102.0) / risk >= 2.5 - 1e-12
    assert plan["final_reward_r"] == pytest.approx(2.5)
    gaps = [plan["targets"][0] - 102.0,
            plan["targets"][1] - plan["targets"][0],
            plan["targets"][2] - plan["targets"][1]]
    assert gaps == pytest.approx([gaps[0]] * 3)
