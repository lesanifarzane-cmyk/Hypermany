import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pandas as pd

from analysis.models import EvidenceItem, SignalCandidate, generate_viva_signal_id, iso_now, utc_now
from analysis.quality_engine import evaluate_confirmation
from analysis.risk import build_money_management
from bot.messages_v7 import build_confirmed_message, build_educational_message


def make_candidate(status="EDUCATIONAL", score=9):
    return SignalCandidate(
        signal_id=generate_viva_signal_id("BTCUSDT", "SWING", "LSR"),
        symbol="BTCUSDT",
        style="SWING",
        setup_code="LSR",
        setup_name="Liquidity Sweep Retest",
        strategy_fa="جمع‌آوری نقدینگی و بازگشت",
        direction="LONG",
        score=score,
        status=status,
        entry_zone_bottom=99.0,
        entry_zone_top=100.0,
        planned_entry=99.5,
        sl=98.0,
        tp1=106.0,
        tp2=109.0,
        rr_tp1=4.3,
        rr_tp2=6.3,
        bias="BULLISH",
        trigger_timeframe="15m",
        evidence=[
            EvidenceItem(
                "liquidity",
                "جمع‌آوری نقدینگی",
                "قیمت کف قبلی را Sweep کرده، بالای سطح برگشته و برای تأیید نهایی منتظر بسته‌شدن کندل هستیم.",
                True,
                2,
            )
        ],
        confirmations=["سشن نیویورک"],
        warnings=["این تحلیل تا قبل از تأیید دستور ورود نیست."],
        mandatory_gates={"htf": True, "sweep": True, "poi": True, "rr": True},
        market={"turnover24h": 1_000_000_000, "spread_pct": 0.02},
        metadata={"atr": 1.0, "touched": False, "session": "NEW_YORK"},
        created_at=(utc_now() - timedelta(hours=1)).isoformat(timespec="seconds"),
        expires_at=(utc_now() + timedelta(hours=4)).isoformat(timespec="seconds"),
    )


class V7ModelTests(unittest.TestCase):
    def test_viva_signal_id_contains_style_and_prefix(self):
        value = generate_viva_signal_id("ETHUSDT", "SCALP", "TLR")
        self.assertTrue(value.startswith("viva-ETH-SC-TLR-"))

    def test_public_code_has_k_prefix_and_six_digits(self):
        from analysis.models import generate_viva_public_code
        self.assertRegex(generate_viva_public_code("PINVAL"), r"^VIVA-PINVAL-K\d{6}$")

    def test_educational_label_is_unambiguous(self):
        text = build_educational_message(make_candidate())
        self.assertIn("این پیام تأیید ورود نیست", text)
        self.assertIn("فقط برای رصد بازار و اهداف آموزشی", text)
        self.assertIn("جمع‌آوری نقدینگی", text)
        self.assertNotIn("ENTRY CONFIRMED", text)

    def test_confirmed_message_has_numbered_reason_and_risk(self):
        candidate = make_candidate("CONFIRMED", 9)
        candidate.confirmed_at = iso_now()
        text = build_confirmed_message(candidate)
        self.assertIn("ENTRY CONFIRMED", text)
        self.assertIn("1. جمع‌آوری نقدینگی", text)
        self.assertIn("مدیریت سرمایه بهینه", text)
        self.assertIn("viva-", text)

    def test_lifecycle_chart_stays_on_trigger_tf_while_tool_is_young(self):
        from unittest.mock import patch
        from bot.messages_v7 import _lifecycle_chart_frame
        candidate = make_candidate("CONFIRMED", 9)
        candidate.trigger_timeframe = "15m"
        candidate.confirmed_at = iso_now()
        candidate.metadata["tool_anchor_ts"] = iso_now()
        candidate.metadata["tool_entry_ts"] = iso_now()
        narrow = pd.DataFrame({"timestamp": pd.date_range("2026-01-01", periods=3, freq="15min"), "open":[100]*3,"high":[102]*3,"low":[99]*3,"close":[100]*3,"volume":[1]*3})
        wide = pd.DataFrame({"timestamp": pd.date_range("2026-01-01", periods=3, freq="30min"), "open":[100]*3,"high":[112]*3,"low":[97]*3,"close":[100]*3,"volume":[1]*3})
        # Viva 09-20 time-axis law: while fewer than 40 candles have printed
        # past the tool, the tape stays on the position's own trigger TF.
        with patch("data.fetcher.get_klines", side_effect=lambda _s, tf, *_a, **_k: narrow if tf == "15m" else wide):
            frame = _lifecycle_chart_frame(candidate, [candidate.planned_entry, candidate.sl, candidate.tp1, candidate.tp2])
        self.assertIs(frame, narrow)
        self.assertEqual(candidate.metadata["chart_view_tf"], "15m")
        self.assertEqual(candidate.metadata["chart_view_note"], "")

    def test_opted_final_chart_uses_the_single_1h_to_2h_temporal_step(self):
        from unittest.mock import patch
        from bot.messages_v7 import _lifecycle_chart_frame
        candidate = make_candidate("CONFIRMED", 9)
        candidate.setup_code = "TECHCLASSIC"
        candidate.trigger_timeframe = "1h"
        entry = datetime.now(timezone.utc).replace(
            tzinfo=None, minute=0, second=0, microsecond=0)
        candidate.confirmed_at = entry.isoformat(sep=" ")
        candidate.metadata.update({
            "market": "FUTURES",
            "tool_anchor_ts": str(entry - timedelta(hours=55)),
            "tool_entry_ts": str(entry),
            "target_ladder": {
                "targets": [106.0, 110.0, 114.0],
                "weights": [60, 20, 20], "hit_index": 1, "closed": False},
        })
        rows = [{"timestamp": entry + timedelta(hours=i + 1),
                 "open": 101.0, "high": 101.4, "low": 100.7, "close": 101.0,
                 "volume": 1000} for i in range(55)]
        hourly = pd.DataFrame(rows)
        two_hour = pd.DataFrame({
            "timestamp": pd.date_range(entry - timedelta(hours=78), periods=40,
                                       freq="2h"),
            "open": [101.0] * 40, "high": [101.4] * 40, "low": [100.7] * 40,
            "close": [101.0] * 40, "volume": [4000] * 40})
        with patch("data.fetcher.get_klines",
                   side_effect=lambda _s, tf, *_a, **_k: two_hour if tf == "2h" else hourly):
            native = _lifecycle_chart_frame(candidate, [], now=entry + timedelta(hours=56))
            self.assertIs(native, hourly)
            self.assertEqual(candidate.metadata["chart_view_tf"], "1h")
            frame = _lifecycle_chart_frame(
                candidate, [], now=entry + timedelta(hours=56),
                allow_higher_tf=True)
        self.assertIs(frame, two_hour)
        self.assertEqual(candidate.metadata["chart_view_tf"], "2h")
        self.assertEqual(candidate.metadata["chart_tf_scale"], 0.5)
        self.assertIn("نمایش داده شده است", candidate.metadata["chart_view_note"])
        self.assertIn("۲ ساعته", candidate.metadata["chart_view_note"])

    def test_branded_confirmed_chart_is_a_full_resolution_png(self):
        """The aspect stays and the source remains high resolution, while the
        empirically safe 144-DPI cap avoids Railway's transient OOM peak."""
        from bot.messages_v7 import generate_chart

        candidate = make_candidate("CONFIRMED", 9)
        candidate.confirmed_at = iso_now()
        timestamps = pd.date_range("2026-01-01", periods=100, freq="15min")
        closes = [99.0 + index * 0.01 for index in range(100)]
        frame = pd.DataFrame({
            "timestamp": timestamps,
            "open": [value - 0.08 for value in closes],
            "high": [value + 0.22 for value in closes],
            "low": [value - 0.20 for value in closes],
            "close": closes,
            "volume": [1000 + index * 3 for index in range(100)],
            "turnover": [100000 + index * 100 for index in range(100)],
        })
        image = generate_chart(frame, candidate, confirmed=True)
        self.assertIsNotNone(image)
        self.assertEqual(image[:8], b"\x89PNG\r\n\x1a\n")
        _w = int.from_bytes(image[16:20], "big")
        _h = int.from_bytes(image[20:24], "big")
        self.assertEqual((_w, _h), (2160, 1224))          # 15×8.5in @144dpi
        self.assertAlmostEqual(_w / _h, 15 / 8.5, places=3)   # shape unchanged

    def test_money_management_caps_margin(self):
        # «مدیریت سرمایه استاندارد» math → pin the profile flag off
        # («مدیریت ویوا» is the live default since 09-20).
        candidate = make_candidate("CONFIRMED", 9)
        from tests.test_trade_management import _forced_profile
        with _forced_profile(False):
            plan = build_money_management(candidate, account=1000)
            self.assertLessEqual(plan["margin_pct"], 5.0001)
            self.assertLessEqual(plan["margin_limit_pct"], 5.0)
            self.assertGreater(plan["leverage"], 0)
            self.assertLessEqual(plan["leverage"], 20)
            self.assertLessEqual(plan["risk_pct"], 1.01)
        # and under «مدیریت ویوا» the same candidate sizes from his table
        v = build_money_management(candidate, account=1000)
        self.assertEqual(v.get("profile"), "VIVA")
        self.assertEqual(v["margin"], 50.0)
        self.assertEqual(v["leverage"], 20)

    def test_quality_controls_three_to_five_percent_margin_and_leverage(self):
        from analysis.risk import quality_plan, suggested_leverage

        self.assertEqual(quality_plan(7)["margin_pct"], 3.0)
        self.assertEqual(quality_plan(10)["margin_pct"], 5.0)
        self.assertEqual(suggested_leverage(7, 0.01), 5)
        self.assertEqual(suggested_leverage(10, 0.01), 20)
        self.assertLess(suggested_leverage(10, 0.08), 20)

    def test_liquidity_invalidation_is_beyond_poi_and_dynamic_buffer(self):
        from analysis.setups_v7 import _liquidity_protected_invalidation

        frame = pd.DataFrame({
            "timestamp": pd.date_range("2026-01-01", periods=9, freq="15min"),
            "high": [102, 103, 102, 104, 102, 103, 102, 104, 103],
            "low": [99, 98, 99, 97.5, 99, 98.2, 99, 97.8, 99],
        })
        result = _liquidity_protected_invalidation(
            frame, {"bottom": 99.0, "top": 100.0}, "LONG", 1.0, "SWING", 0.05
        )
        self.assertLess(result["price"], result["liquidity_anchor"])
        self.assertLessEqual(result["liquidity_anchor"], 99.0)
        # Viva 09-20 round 11: «بدون atr / پشت آخرین سویینگ با بافر» → the
        # buffer is the standard price allowance (5 ticks or 0.10%), NOT ATR.
        self.assertEqual(result.get("no_atr"), True)
        self.assertGreaterEqual(result["buffer"], 0.0975)      # ≥ 0.10% of ~97.5
        self.assertLess(result["buffer"], 0.35)                # no ATR term left
        # the anchor is the MOST RECENT swing low below the POI edge
        self.assertAlmostEqual(result["liquidity_anchor"], 97.5, places=6)

    def test_bybit_tradfi_asset_classification(self):
        from data.universe import _asset_class

        self.assertEqual(_asset_class({"symbol": "EURUSD", "baseCoin": "EUR", "quoteCoin": "USD"}), "FOREX")
        self.assertEqual(_asset_class({"symbol": "XAUUSDT", "baseCoin": "XAU", "quoteCoin": "USDT"}), "METAL")
        self.assertEqual(_asset_class({"symbol": "AAPLUSDT", "symbolType": "TradFi Stock"}), "EQUITY")

    def test_dynamic_universe_excludes_forex_when_crypto_metals_only(self):
        from data import universe

        forex = [
            ("EURUSD", "EUR", "USD", 20_000_000),
            ("GBPUSD", "GBP", "USD", 18_000_000),
            ("USDJPY", "USD", "JPY", 16_000_000),
            ("USDCAD", "USD", "CAD", 14_000_000),
        ]
        instruments = [
            {
                "symbol": symbol,
                "baseCoin": base,
                "quoteCoin": quote,
                "settleCoin": "USDT",
                "status": "Trading",
                "contractType": "LinearPerpetual",
                "launchTime": "0",
                "leverageFilter": {"maxLeverage": "20"},
            }
            for symbol, base, quote, _turnover in forex
        ]
        tickers = [
            {
                "symbol": symbol,
                "bid1Price": "1.0000",
                "ask1Price": "1.0005",
                "lastPrice": "1.0002",
                "turnover24h": str(turnover),
                "volume24h": str(turnover),
            }
            for symbol, _base, _quote, turnover in forex
        ]
        now = pd.Timestamp.now(tz="UTC").tz_localize(None)
        timestamps = list(pd.date_range(end=now.normalize() - pd.Timedelta(days=1), periods=7, freq="D")) + [now.normalize()]

        def daily_for(symbol, *_args, **_kwargs):
            current = next(item[3] for item in forex if item[0] == symbol)
            return pd.DataFrame({
                "timestamp": timestamps,
                "turnover": [10_000_000] * 7 + [current],
            })

        with (
            patch.object(universe, "get_instruments", return_value=instruments),
            patch.object(universe, "get_tickers", return_value=tickers),
            patch.object(universe, "get_klines", side_effect=daily_for),
            patch("data.ranking.get_global_ranking", return_value={}),
            patch("data.ranking.get_ranked_symbols", return_value=[]),
            patch("data.ourbit.get_ourbit_tickers", return_value=[]),
            patch("data.ourbit.get_contract_details", return_value={}),
            patch("data.ourbit.get_ourbit_hot_contracts", return_value=[]),
        ):
            symbols, metrics = universe.DynamicUniverse()._build()

        selected_forex = [symbol for symbol in symbols if metrics[symbol]["asset_class"] == "FOREX"]
        self.assertEqual(selected_forex, [])

    def test_confirmation_uses_closed_trigger_after_touch(self):
        times = pd.date_range(end=pd.Timestamp.utcnow().tz_localize(None), periods=30, freq="15min")
        rows = []
        for i, timestamp in enumerate(times):
            rows.append({
                "timestamp": timestamp,
                "open": 100.0,
                "high": 100.4,
                "low": 99.2 if i >= 25 else 99.7,
                "close": 100.0,
                "volume": 1000.0,
                "turnover": 100000.0,
            })
        rows[-2].update({"open": 99.9, "high": 100.3, "low": 99.4, "close": 100.0, "volume": 1000})
        rows[-1].update({"open": 99.8, "high": 101.5, "low": 99.5, "close": 101.2, "volume": 2500})
        frame = pd.DataFrame(rows)
        candidate = make_candidate(score=8)
        # This fixture represents a 1.2 ATR context; the confirmation is close
        # enough to the POI and must not be classified as a chased entry.
        candidate.metadata["atr"] = 2.2
        confirmed, candidate, _ = evaluate_confirmation(candidate, frame)
        self.assertTrue(confirmed)
        self.assertEqual(candidate.status, "CONFIRMED")
        self.assertGreaterEqual(candidate.score, 9)

        first_score = candidate.score
        first_confirmed_at = candidate.confirmed_at
        candidate.status = "APPROACHING"
        confirmed, candidate, _ = evaluate_confirmation(candidate, frame)
        self.assertTrue(confirmed)
        self.assertEqual(candidate.score, first_score)
        self.assertEqual(candidate.confirmed_at, first_confirmed_at)


class V7PublicationFlowTests(unittest.TestCase):
    def test_late_confirmation_is_cancelled_before_telegram_or_result_monitoring(self):
        import main as scanner_main

        candidate = make_candidate("APPROACHING", 9)
        candidate.confirmed_at = iso_now()
        candidate.metadata["technical_confirmation_complete"] = True
        frame = pd.DataFrame({"close": [100.0]})
        with (
            patch.object(scanner_main, "get_active_candidates", return_value=[candidate]),
            patch.object(
                scanner_main,
                "_candidate_market_frames",
                return_value={(candidate.symbol, candidate.trigger_timeframe): (frame, frame, 100.0)},
            ),
            patch.object(scanner_main, "save_confirmed_signal", return_value=True),
            patch.object(scanner_main, "is_confirmation_published", return_value=False),
            patch.object(scanner_main, "send_confirmed", return_value=False),
            patch.object(scanner_main, "mark_confirmation_published") as mark_mock,
            patch.object(scanner_main, "update_candidate"),
            patch.object(scanner_main, "update_symbol_lock"),
        ):
            stats = scanner_main.monitor_candidates()

        mark_mock.assert_not_called()
        self.assertEqual(stats["confirmed"], 0)
        self.assertEqual(stats["confirmation_timing_missed"], 1)
        self.assertEqual(candidate.status, "CANCELLED")
        self.assertTrue(candidate.metadata["confirmation_consumed"])
        self.assertEqual(
            candidate.metadata["cancel_reason"],
            "ENTRY_CROSSED_BEFORE_CONFIRMATION_PUBLICATION")
        self.assertFalse(candidate.metadata.get("publication_pending", False))


class V7PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        from database import db
        from database import candidate_store
        db.USE_POSTGRES = False
        db.DB_PATH = os.path.join(self.tempdir.name, "signals.db")
        # the supported escape hatch (candidate_store resolves it per call):
        # keeps these tests hermetic even when Supabase creds sit in the env
        os.environ["CANDIDATE_DB_BACKEND"] = "sqlite"
        os.environ["CANDIDATE_DB_PATH"] = os.path.join(self.tempdir.name, "candidates.db")
        candidate_store.init_candidate_store()
        from database.repository_v7 import init_v7_schema
        init_v7_schema()

    def tearDown(self):
        for key in ("CANDIDATE_DB_BACKEND", "CANDIDATE_DB_PATH"):
            os.environ.pop(key, None)
        self.tempdir.cleanup()

    def test_public_code_registry_retries_collision_and_never_reassigns(self):
        from database.repository_v7 import reserve_public_code
        first, second = make_candidate("EDUCATIONAL", 7), make_candidate("EDUCATIONAL", 7)
        # preferred codes are honoured ONLY within the candidate's own family
        first.setup_code = second.setup_code = "PINBAR"
        first.metadata["public_code"] = "VIVA-PINBAR-K100000"
        second.metadata["public_code"] = "VIVA-PINBAR-K100000"
        first_code = reserve_public_code(first)
        second_code = reserve_public_code(second)
        self.assertEqual(first_code, "VIVA-PINBAR-K100000")
        self.assertNotEqual(second_code, first_code)
        self.assertRegex(second_code, r"^VIVA-[A-Z0-9]+-K\d{6}$")
        self.assertEqual(reserve_public_code(first), first_code)

    def test_reserve_rejects_foreign_family_carryover(self):
        """Zone-absorb may hand a candidate a code minted for ANOTHER setup
        family; the registry must refuse the lie and mint the matching one,
        while SAME-family carry-over stays honoured (codes are permanent)."""
        from database.repository_v7 import reserve_public_code
        cand = make_candidate()
        cand.setup_code = "TECHCLASSIC"
        cand.signal_id = "viva-familyguard-cross-0001"
        cand.metadata["public_code"] = "VIVA-TLBREAK-K999999"
        code = reserve_public_code(cand)
        self.assertRegex(code, r"^VIVA-TECE-T\d{6}$")
        same = make_candidate()
        same.setup_code = "TECHCLASSIC"
        same.signal_id = "viva-familyguard-same-0002"
        same.metadata["public_code"] = "VIVA-TECE-T222222"
        self.assertEqual(reserve_public_code(same), "VIVA-TECE-T222222")

    def test_unconfirmed_cannot_enter_signal_history(self):
        from database.repository_v7 import save_confirmed_signal
        with self.assertRaises(ValueError):
            save_confirmed_signal(make_candidate("EDUCATIONAL", 7))

    def test_independent_same_symbol_candidates_can_coexist_but_exact_duplicate_cannot(self):
        from database.candidate_store import add_candidate

        first = make_candidate("EDUCATIONAL", 7)
        independent = make_candidate("EDUCATIONAL", 9)
        independent.style = "SCALP"
        independent.setup_code = "TLR"
        independent.direction = "SHORT"
        duplicate = make_candidate("EDUCATIONAL", 9)
        # Reservation dedupe is evidence-based by design. Geometry-less legacy
        # rows are ID-isolated, so give the true twin a shared detector lineage
        # while leaving the independent scenario genuinely independent.
        first.metadata["alert_lineage_key"] = "test-v7-exact-twin"
        duplicate.metadata["alert_lineage_key"] = "test-v7-exact-twin"
        self.assertTrue(add_candidate(first))
        self.assertTrue(add_candidate(independent))
        self.assertFalse(add_candidate(duplicate))

    def test_durable_lock_is_per_candidate_not_symbol_wide(self):
        from database.repository_v7 import acquire_symbol_lock, release_symbol_lock

        first = make_candidate("EDUCATIONAL", 7)
        second = make_candidate("EDUCATIONAL", 9)
        self.assertTrue(acquire_symbol_lock(first))
        self.assertTrue(acquire_symbol_lock(second))
        release_symbol_lock(first.symbol, first.signal_id)
        # Re-acquiring the same live candidate remains correctly rejected.
        self.assertFalse(acquire_symbol_lock(second))

    def test_staged_confirmation_is_hidden_until_publication_is_committed(self):
        from database.repository_v7 import mark_confirmation_published, save_confirmed_signal
        from database.db import get_active_signals, get_recent_signals
        candidate = make_candidate("CONFIRMED", 9)
        candidate.confirmed_at = iso_now()
        self.assertTrue(save_confirmed_signal(candidate))

        # Technical confirmation alone is not execution history.
        self.assertEqual(get_recent_signals(), [])
        self.assertEqual(get_active_signals(), [])

        mark_confirmation_published(candidate.signal_id)
        self.assertEqual(len(get_recent_signals()), 1)
        self.assertEqual(len(get_recent_signals(source="lsr")), 1)
        self.assertEqual(get_recent_signals(source="PINWALLQ"), [])
        self.assertEqual(len(get_active_signals()), 1)
        self.assertTrue(get_recent_signals()[0]["signal_id"].startswith("viva-"))

    def test_staged_symbol_lock_is_released_by_cancellation(self):
        from database.repository_v7 import (
            cancel_staged_confirmation,
            has_unresolved_symbol,
            save_confirmed_signal,
        )

        candidate = make_candidate("CONFIRMED", 9)
        candidate.confirmed_at = iso_now()
        save_confirmed_signal(candidate)
        # One pending position must not consume Viva's configured 3-position
        # paper capacity on this symbol/trigger.
        self.assertFalse(has_unresolved_symbol(candidate.symbol))
        cancel_staged_confirmation(candidate.signal_id)
        self.assertFalse(has_unresolved_symbol(candidate.symbol))

    def test_trade_monitor_processes_tp1_then_breakeven_chronologically(self):
        from database import repository_v7
        from database.repository_v7 import mark_confirmation_published, save_confirmed_signal
        from database.db import get_recent_signals

        candidate = make_candidate("CONFIRMED", 9)
        confirmed_time = utc_now().replace(microsecond=0)
        candidate.confirmed_at = confirmed_time.isoformat(timespec="seconds")
        self.assertTrue(save_confirmed_signal(candidate))
        mark_confirmation_published(candidate.signal_id)

        frame = pd.DataFrame([
            # Real Entry touch first: confirmation alone must not arm TP/SL.
            {
                "timestamp": confirmed_time.replace(tzinfo=None) + timedelta(minutes=15),
                "open": 100.0, "high": 100.2, "low": 99.4, "close": 99.8,
                "volume": 1000, "turnover": 100000,
            },
            {
                "timestamp": confirmed_time.replace(tzinfo=None) + timedelta(minutes=30),
                "open": 100.0, "high": 106.5, "low": 100.0, "close": 105.0,
                "volume": 1000, "turnover": 100000,
            },
            {
                "timestamp": confirmed_time.replace(tzinfo=None) + timedelta(minutes=45),
                "open": 105.0, "high": 105.2, "low": 99.4, "close": 100.0,
                "volume": 1000, "turnover": 100000,
            },
        ])
        original = repository_v7.get_klines
        repository_v7.get_klines = lambda *args, **kwargs: frame
        try:
            # First cycle records only the fill; later candles are managed in
            # the next cycle, never retroactively credited before Entry.
            self.assertEqual(repository_v7.monitor_confirmed_trades(), [])
            events = repository_v7.monitor_confirmed_trades()
        finally:
            repository_v7.get_klines = original
        # Ladder v3 under the 09-20 TF ceiling («مدیریت ویوا» §4): entry 100
        # on 15m → final target capped at 5% = 105, five equal segments, so
        # TP1/TP2/TP3 = 101/102/103 with weights 40/30/30. Candle 2 prints all
        # three exits in order and the ladder completes (weight exhausted);
        # candle 3's dip is already post-close — everything strictly
        # chronological and the zero-weight TP4/TP5 pills emit NO receipts.
        self.assertEqual([event["event"] for event in events],
                         ["TP1", "TP2", "TP3", "LADDER_COMPLETE", "CLOSED"])
        self.assertEqual(events[-1]["result"], "WIN")
        self.assertGreater(get_recent_signals()[0]["pnl_pct"], 0)

    def test_unpublished_and_legacy_rows_are_quarantined_everywhere(self):
        from config import get_settings
        from database import db, repository_v7
        from database.db import get_dashboard_summary, get_recent_signals, get_strategy_performance
        from database.repository_v7 import save_confirmed_signal

        unpublished = make_candidate("CONFIRMED", 9)
        unpublished.confirmed_at = iso_now()
        legacy = make_candidate("CONFIRMED", 9)
        legacy.confirmed_at = iso_now()
        self.assertTrue(save_confirmed_signal(unpublished))
        self.assertTrue(save_confirmed_signal(legacy))

        p = db._ph()
        truth = "TRUE" if db.USE_POSTGRES else "1"
        with db.db_cursor() as cursor:
            cursor.execute(
                f"""
                UPDATE signals
                SET strategy_version={p}, status='CONFIRMED',
                    confirmation_sent={truth}, confirmation_sent_at={p},
                    result='WIN', pnl_pct=3.0, closed_at={p}
                WHERE signal_id={p}
                """,
                ("smc-core-6.0", iso_now(), iso_now(), legacy.signal_id),
            )

        with patch.object(repository_v7, "get_klines") as get_klines_mock:
            self.assertEqual(repository_v7.monitor_confirmed_trades(), [])
            get_klines_mock.assert_not_called()
        self.assertEqual(get_recent_signals(), [])
        self.assertEqual(get_strategy_performance(), [])
        self.assertEqual(get_dashboard_summary()["total_signals"], 0)
        self.assertEqual(get_settings().strategy_version, repository_v7.SETTINGS.strategy_version)

    def test_result_sender_fails_closed_without_matching_publication_proof(self):
        from config import get_settings
        from bot import messages_v7
        from database import db
        from database.repository_v7 import mark_confirmation_published, save_confirmed_signal

        candidate = make_candidate("CONFIRMED", 9)
        candidate.confirmed_at = iso_now()
        save_confirmed_signal(candidate)
        mark_confirmation_published(candidate.signal_id)
        with db.db_cursor() as cursor:
            cursor.execute(
                f"UPDATE signals SET result='WIN', pnl_pct=2.0, closed_at={db._ph()} "
                f"WHERE signal_id={db._ph()}",
                (iso_now(), candidate.signal_id),
            )

        valid_event = {
            "event": "CLOSED",
            "signal_id": candidate.signal_id,
            "symbol": candidate.symbol,
            "style": candidate.style,
            "result": "WIN",
            "pnl": 2.0,
            "profit_usd": 20.0,
            "strategy_version": get_settings().strategy_version,
            "confirmed_at": candidate.confirmed_at,
            "confirmation_sent": True,
        }
        with (
            patch.object(messages_v7, "_stage_file_id", return_value="FINAL-FILE"),
            patch.object(messages_v7, "_stage_delivered", return_value=False),
            patch.object(messages_v7, "send_signal_separator", return_value=1),
            patch.object(messages_v7, "_post_stage_chart_then_text",
                         return_value=(901, 902)) as post_mock,
            patch.object(messages_v7, "tf_channel_mark_hit", return_value=True),
        ):
            self.assertEqual(messages_v7.send_trade_result(valid_event), 902)
            self.assertFalse(messages_v7.send_trade_result(
                {**valid_event, "strategy_version": "v6"}))
            self.assertFalse(messages_v7.send_trade_result(
                {**valid_event, "result": "LOSS"}))
            self.assertEqual(post_mock.call_count, 1)
            self.assertEqual(post_mock.call_args.kwargs["file_id"], "FINAL-FILE")

    def test_confirmed_publication_resumes_without_duplicate_chart(self):
        from bot import messages_v7

        candidate = make_candidate("CONFIRMED", 9)
        candidate.confirmed_at = iso_now()
        def _photo(*args, **kwargs):
            messages_v7._LAST_PHOTO_FILE[101] = "CONFIRM-FILE"
            return 101

        with (
            patch.object(messages_v7, "generate_chart", return_value=b"chart") as chart_mock,
            patch.object(messages_v7, "send_photo", side_effect=_photo) as photo_mock,
            patch.object(messages_v7, "send_message", return_value=102) as message_mock,
            patch.object(messages_v7, "CHAT_ID_EXECUTION", "-100TEST"),
            patch.object(messages_v7, "CHAT_ID_VIVA_SIGNALS", ""),
        ):
            # The first call creates/uploads one confirmation artifact; retry
            # resolves from its destination receipt without rendering or posting.
            self.assertTrue(messages_v7.send_confirmed(candidate, pd.DataFrame({"x": [1]})))
            self.assertTrue(messages_v7.send_confirmed(candidate, pd.DataFrame({"x": [1]})))
            self.assertEqual(chart_mock.call_count, 1)
            self.assertEqual(photo_mock.call_count, 1)
            self.assertEqual(message_mock.call_count, 1)
            self.assertTrue(candidate.metadata["confirmation_chart_sent"])
            self.assertTrue(candidate.metadata["confirmation_message_sent"])


if __name__ == "__main__":
    unittest.main()
