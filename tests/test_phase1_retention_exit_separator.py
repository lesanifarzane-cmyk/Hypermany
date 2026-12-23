"""Phase 1 tests: retention guard/cleanup, 4-tier WALLET_EXIT/flip, separator."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from analysis.models import SignalCandidate
from analysis.trade_management import build_ladder
from smart_money.aggregate import (
    format_aggregate_trade_fa,
    format_exit_fa,
    open_cohorts,
)
from smart_money.aggregate_runtime import (
    AggregateCoordinator,
    AggregateOutboxWorker,
    evaluate_wallet_exit_policy,
)
from data.fetcher import MarketBundle
from smart_money.models import (
    EventOrigin,
    EventType,
    PositionEvent,
    PositionState,
    TradeStyle,
    WalletMetrics,
)
from smart_money.selection import TIER_A_ALT_CORE, SelectionDecision
from smart_money.store import SqlRadarStore
from smart_money.telegram import (
    DEFAULT_SEPARATOR_STICKER_PATH,
    DEFAULT_SEPARATOR_TEXT,
    ChannelSeparatorHelper,
)


def _w(i: int) -> str:
    return f"0x{i:040x}"


def _retention_schema(path: Path) -> None:
    with sqlite3.connect(path) as c:
        c.executescript(
            """
            CREATE TABLE signals(
                signal_id TEXT PRIMARY KEY, created_at TEXT, confirmed INTEGER,
                confirmation_sent INTEGER, confirmed_at TEXT, result TEXT,
                status TEXT, closed_at TEXT
            );
            CREATE TABLE active_signals(signal_id TEXT PRIMARY KEY);
            CREATE TABLE signal_symbol_locks(symbol TEXT PRIMARY KEY, expires_at TEXT);
            CREATE TABLE signal_candidates(
                signal_id TEXT PRIMARY KEY, status TEXT, created_at TEXT,
                updated_at TEXT, telegram_purged_at TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE signal_public_code_registry(
                public_code TEXT PRIMARY KEY, signal_id TEXT, created_at TEXT
            );
            CREATE TABLE signal_telegram_events(
                signal_id TEXT, event_key TEXT, created_at TEXT,
                PRIMARY KEY(signal_id,event_key)
            );
            CREATE TABLE bot_kv(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT);
            CREATE TABLE smart_money_aggregate_trades(
                trade_id TEXT PRIMARY KEY, status TEXT,
                cohort_signature TEXT, ladder_json TEXT
            );
            """
        )


def test_retention_guards_open_sm_trades_and_cleans_spot_deephist_confirmed(
    tmp_path, monkeypatch
):
    db = tmp_path / "ret.sqlite"
    _retention_schema(db)
    old = "2026-01-01 00:00:00"
    recent = "2026-12-16 00:00:00"
    with sqlite3.connect(db) as c:
        c.execute(
            "INSERT INTO signals VALUES (?,?,?,?,?,?,?,?)",
            ("sig-closed", old, 1, 1, old, "WIN", "CONFIRMED", old),
        )
        c.execute(
            "INSERT INTO signals VALUES (?,?,?,?,?,?,?,?)",
            ("sig-open", old, 1, 1, old, "", "CONFIRMED", None),
        )
        c.execute(
            "INSERT INTO signal_candidates VALUES (?,?,?,?,?)",
            ("sig-closed", "CONFIRMED", old, old, ""),
        )
        c.execute(
            "INSERT INTO signal_candidates VALUES (?,?,?,?,?)",
            ("sig-open", "CONFIRMED", old, old, ""),
        )
        c.execute(
            "INSERT INTO signal_candidates VALUES (?,?,?,?,?)",
            ("cand-dead-4d", "DEAD_GATE", "2026-12-12 00:00:00", "2026-12-12 00:00:00", "2026-12-12 01:00:00"),
        )
        c.execute(
            "INSERT INTO smart_money_aggregate_trades VALUES (?,?,?,?)",
            ("smagg-aaa111bbb222ccc333ddd444", "OPEN", "aaa111bbb222ccc333ddd444",
             json.dumps({"public_code": "VIVA-HYMY-P0000042"})),
        )
        c.execute(
            "INSERT INTO smart_money_aggregate_trades VALUES (?,?,?,?)",
            ("smagg-zzz999yyy888xxx777www666", "CLOSED", "zzz999yyy888xxx777www666",
             json.dumps({"public_code": "VIVA-HYMY-P0000001"})),
        )
        kv_rows = [
            ("render_identity:smagg-aaa111bbb222-1h", "{}", old),
            ("zoom_freeze:smagg-aaa111bbb222ccc333ddd444", "{}", old),
            ("render_identity:VIVA-HYMY-P0000042", "{}", old),
            ("render_identity:smagg-zzz999yyy888-1h", "{}", old),
            ("render_identity:orphan-old", "{}", old),
            ("deephist:BTCUSDT", "{}", recent),
            ("spot_chain|VIVA-SPOT-1", "{}", recent),
            ("lifecycle_artifact:VIVA-SPOT-1:spot_s1", "{}", recent),
            ("spotlight:keep", "{}", recent),
            ("telegram_delete_receipt:old1", "{}", old),
            ("app_msg|sig-closed|confirm", "{}", old),
            ("app_chart|sig-closed", "{}", old),
            ("setup_chain|ORPHAN", "{}", old),
        ]
        c.executemany("INSERT INTO bot_kv VALUES (?,?,?)", kv_rows)

    monkeypatch.setenv("CANDIDATE_DB_BACKEND", "sqlite")
    monkeypatch.setenv("CANDIDATE_DB_PATH", str(db))
    monkeypatch.setenv("SPOT_ENGINE_ENABLED", "0")

    from database.retention import run_one_shot_cleanup_if_needed

    now = datetime(2026, 12, 17, tzinfo=timezone.utc)
    res = run_one_shot_cleanup_if_needed(batch_limit=100, vacuum=False, now=now)
    assert res["skipped"] is False
    assert res["deleted"]["deephist"] == 1
    assert res["deleted"]["spot_kv"] == 1
    assert res["deleted"]["spot_artifacts"] == 1
    assert res["deleted"]["purged_candidates_3d"] == 1
    assert res["deleted"]["settled_confirmed_candidates"] == 1

    # Second call is a no-op because sentinel is persisted.
    assert run_one_shot_cleanup_if_needed(vacuum=False, now=now)["skipped"] is True

    with sqlite3.connect(db) as c:
        keys = {r[0] for r in c.execute("SELECT key FROM bot_kv").fetchall()}
        cands = {r[0] for r in c.execute("SELECT signal_id FROM signal_candidates").fetchall()}
        sigs = {r[0] for r in c.execute("SELECT signal_id FROM signals").fetchall()}

    # OPEN Smart Money geometry & non-spot keys survive.
    assert "render_identity:smagg-aaa111bbb222-1h" in keys
    assert "zoom_freeze:smagg-aaa111bbb222ccc333ddd444" in keys
    assert "render_identity:VIVA-HYMY-P0000042" in keys
    assert "spotlight:keep" in keys
    assert "retention_phase1_cleanup_v1" in keys
    # CLOSED SM orphan, deephist, legacy spot, delete receipts, settled receipts removed.
    for gone in (
        "render_identity:smagg-zzz999yyy888-1h",
        "render_identity:orphan-old",
        "deephist:BTCUSDT",
        "spot_chain|VIVA-SPOT-1",
        "lifecycle_artifact:VIVA-SPOT-1:spot_s1",
        "telegram_delete_receipt:old1",
        "app_msg|sig-closed|confirm",
        "app_chart|sig-closed",
        "setup_chain|ORPHAN",
    ):
        assert gone not in keys
    # Canonical signals stay; only open confirmed candidate stays.
    assert sigs == {"sig-closed", "sig-open"}
    assert cands == {"sig-open"}


def test_retention_sql_has_no_raw_percent_literals_and_default_apply_is_on(
    tmp_path, monkeypatch
):
    db = tmp_path / "pgsafe.sqlite"
    _retention_schema(db)
    monkeypatch.setenv("CANDIDATE_DB_BACKEND", "sqlite")
    monkeypatch.setenv("CANDIDATE_DB_PATH", str(db))

    import database.retention as ret

    orig_conn = ret._connection
    raw_percent_sql: list[str] = []

    class _StrictConn:
        def __init__(self, inner):
            self._inner = inner

        def execute(self, sql, params=()):
            pg_sql = sql.replace("?", "%s")
            # Simulate psycopg2's % interpolation check.
            try:
                pg_sql % tuple(params)
            except Exception as exc:
                raw_percent_sql.append(f"{exc}: {sql}")
            return self._inner.execute(sql, params)

    from contextlib import contextmanager

    @contextmanager
    def _wrapped():
        with orig_conn() as inner:
            yield _StrictConn(inner)

    monkeypatch.setattr(ret, "_connection", _wrapped)
    ret.run_retention(dry_run=True)
    ret.run_one_shot_cleanup_if_needed(vacuum=False)
    assert raw_percent_sql == []

    main_src = Path("main.py").read_text(encoding="utf-8")
    assert 'os.getenv("RETENTION_APPLY", "1")' in main_src


def _make_positions(specs, *, asset="BTC", market="PERP", base_ms=1_797_400_000_000):
    out = []
    for idx, (wi, size, entry, mark, opened_offset) in enumerate(specs):
        out.append(
            PositionState(
                wallet=_w(wi), asset=asset, market=market,
                signed_size=Decimal(str(size)),
                entry_price=Decimal(str(entry)),
                mark_price=Decimal(str(mark)),
                position_value=Decimal(str(abs(size) * entry)),
                opened_at_ms=base_ms + opened_offset,
                updated_at_ms=base_ms + opened_offset,
                position_id=f"p{wi}-{idx}",
            )
        )
    return out


def _make_ev(wi, etype, prev_sz, new_sz, price, time_ms, *, asset="BTC", eid="e1", pid=""):
    side = "LONG" if new_sz > 0 else ("SHORT" if new_sz < 0 else ("LONG" if prev_sz > 0 else "SHORT"))
    delta = abs(new_sz - prev_sz)
    return PositionEvent(
        event_id=eid, event_type=etype, base_event_type=etype,
        origin=EventOrigin.LIVE, wallet=_w(wi), asset=asset, market="PERP",
        direction=side, style=TradeStyle.SWING, event_time_ms=time_ms,
        source_fill_id=eid, position_id=pid, previous_position_id=pid,
        parent_event_id="", previous_size=Decimal(str(prev_sz)),
        new_size=Decimal(str(new_sz)), entry_price=Decimal("100"),
        event_price=Decimal(str(price)), notional_usd=Decimal(str(delta * price)),
        leverage=Decimal("5"), closed_pnl=Decimal("0"), fee=Decimal("0"),
        recovered=False,
    )


def _bundle(price=100.0):
    frames = {}
    for tf, freq in (("1h", "h"), ("4h", "4h"), ("1d", "D")):
        stamps = list(pd.date_range("2026-12-01", periods=60, freq=freq))
        frames[tf] = pd.DataFrame({
            "timestamp": stamps,
            "open": [price] * 60, "high": [price * 1.01] * 60,
            "low": [price * 0.99] * 60, "close": [price] * 60,
            "volume": [10.0] * 60,
        })
    return MarketBundle(symbol="BTCUSDT", frames=frames, ticker={"last_price": price})


def _builder(cohort, bundle=None, **_kw):
    entry = float(cohort.planned_entry)
    stop = entry * (0.95 if cohort.direction == "LONG" else 1.05)
    final_t = entry * (1.10 if cohort.direction == "LONG" else 0.90)
    ladder = build_ladder(entry, stop, cohort.direction, {}, final_target=final_t, trigger_tf="4h")
    c = SignalCandidate(
        signal_id=f"sm-{cohort.signature[:8]}", symbol=f"{cohort.asset}USDT",
        style="SWING", setup_code="ALBROX", setup_name="ALBROX", strategy_fa="ALBROX",
        direction=cohort.direction, score=80, status="CONFIRMED",
        entry_zone_bottom=float(cohort.entry_low), entry_zone_top=float(cohort.entry_high),
        planned_entry=entry, sl=stop, tp1=ladder["targets"][0], tp2=ladder["targets"][1],
        rr_tp1=1.5, rr_tp2=2.5, bias="BULLISH", trigger_timeframe="4h",
        metadata={"aggregate_entry_1": entry},
    )
    return SimpleNamespace(
        candidate=c, bundle=bundle, trigger_timeframe="4h",
        pattern_name="ALBROX", stop_price=stop,
        targets=tuple(ladder["targets"]), ladder=ladder, score_key=(8,),
    )


def test_wallet_exit_4tier_hold_loss_consensus_profit_and_single_whale():
    base = 1_797_400_000_000
    positions = _make_positions([
        (1, 1000, 100, 100, 1000),   # $100K
        (2, 1000, 100, 100, 2000),   # $100K
        (3, 1000, 100, 100, 3000),   # $100K
    ], base_ms=base)
    cohort = open_cohorts(positions)[0]
    trade = {
        "trade_id": f"smagg-{cohort.signature}", "asset": "BTC", "market": "PERP",
        "direction": "LONG", "status": "OPEN", "wallets": list(cohort.wallets),
        "position_ids": list(cohort.position_ids), "planned_entry": "100",
        "created_at_ms": base + 5000,
    }
    ladder = {"entry": 100.0, "effective_entry": 100.0}
    pmap = {(p.wallet.lower(), p.asset, p.market): p for p in positions}
    sel = {_w(1), _w(2), _w(3)}

    # 1st small exit at loss (-2%) -> HOLD, backfills member_notionals & records exit.
    ev1 = _make_ev(1, EventType.CLOSE, 1000, 0, 98.0, base + 60_000, eid="e1", pid="p1-0")
    dec, mut, new_ex = evaluate_wallet_exit_policy(
        trade, ladder, events=[ev1], position_map=pmap, selected_wallets=sel,
        now_ms=base + 60_000, reference_price=98.0,
    )
    assert dec is None and mut is True and new_ex is True
    assert len(ladder["exited_member_wallets"]) == 1
    assert ladder["member_notionals"][_w(1)] == 100_000.0

    # 2nd small exit at +0.10% (below +0.35% floor) -> HOLD.
    ev2 = _make_ev(2, EventType.CLOSE, 1000, 0, 100.1, base + 120_000, eid="e2", pid="p2-1")
    dec, _, _ = evaluate_wallet_exit_policy(
        trade, ladder, events=[ev2], position_map=pmap, selected_wallets=sel,
        now_ms=base + 120_000, reference_price=100.1,
    )
    assert dec is None
    assert len(ladder["exited_member_wallets"]) == 2

    # 3rd small exit at loss (-3%) -> EXIT via consensus (>=3).
    ev3 = _make_ev(3, EventType.CLOSE, 1000, 0, 97.0, base + 180_000, eid="e3", pid="p3-2")
    dec, _, _ = evaluate_wallet_exit_policy(
        trade, ladder, events=[ev3], position_map=pmap, selected_wallets=sel,
        now_ms=base + 180_000, reference_price=97.0,
    )
    assert dec is not None and dec["reason"] == "WALLET_EXIT"
    assert "3" in dec["detail"]

    # Profitable single-wallet exit (+0.50% >= +0.35%) -> EXIT.
    ladder_p = {"entry": 100.0, "effective_entry": 100.0}
    ev_p = _make_ev(1, EventType.CLOSE, 1000, 0, 100.5, base + 60_000, eid="ep", pid="p1-0")
    dec_p, _, _ = evaluate_wallet_exit_policy(
        trade, ladder_p, events=[ev_p], position_map=pmap, selected_wallets=sel,
        now_ms=base + 60_000, reference_price=100.5,
    )
    assert dec_p is not None and dec_p["reason"] == "WALLET_EXIT"
    assert "0.50" in dec_p["detail"]

    # Single whale member (>$3M) snapshot disappearance at -5% loss -> WHALE_EXIT.
    ladder_w = {"entry": 100.0, "member_notionals": {_w(1): 3_500_000.0}}
    pmap_w = {k: v for k, v in pmap.items() if k[0] != _w(1)}
    dec_w, _, _ = evaluate_wallet_exit_policy(
        trade, ladder_w, events=[], position_map=pmap_w, selected_wallets=sel,
        now_ms=base + 90_000, reference_price=95.0,
    )
    assert dec_w is not None and dec_w["reason"] == "WHALE_EXIT"
    msg = format_exit_fa(trade, reason="WHALE_EXIT", price=95.0, wallet_count=3,
                         exit_detail=dec_w["detail"])
    assert "WHALE EXIT" in msg and "3.50M" in msg


def test_whale_flip_exits_at_loss_and_opens_opposite_trade_and_window_guard(tmp_path):
    store = SqlRadarStore(tmp_path / "flip.sqlite", use_postgres=False)
    base = 1_797_400_000_000
    for wi in range(1, 6):
        store.upsert_wallet(_w(wi), selected=True)
        m = WalletMetrics(wallet=_w(wi), win_rate_90d=0.72, valid_closed_trades_90d=40,
                          data_complete=True, score=0.9, rank=wi)
        store.set_wallet_analytics(_w(wi), {}, m)
    store.replace_tiered_ranks([
        SelectionDecision(
            metrics=WalletMetrics(wallet=_w(wi), win_rate_90d=0.72,
                                  valid_closed_trades_90d=40, data_complete=True,
                                  score=0.9, rank=wi),
            tier=TIER_A_ALT_CORE, reason="t",
        )
        for wi in range(1, 6)
    ])
    positions = _make_positions([
        (1, 15_000, 100, 100, 1000),  # $1.5M member
        (2, 1_000, 100, 100, 2000),   # $100K member
        (3, 1_000, 100, 100, 3000),   # $100K member
    ], base_ms=base)
    for p in positions:
        store.seed_snapshot(p.wallet, [p], source_time_ms=p.opened_at_ms)

    coord = AggregateCoordinator(
        store, bundle_loader=lambda _a: _bundle(100.0),
        candidate_builder=_builder, require_tiered_wallets=True,
    )
    now1 = base + 10_000
    coord.step(now_ms=now1, publication_ready=False)
    trades = store.list_aggregate_trades(statuses=("OPEN",))
    assert len(trades) == 1
    orig = trades[0]
    assert orig["direction"] == "LONG"
    assert orig["ladder"]["member_notionals"][_w(1)] == 1_500_000.0

    # Non-simultaneous (>30m apart) opposite $6M + exit $1.5M does NOT flip.
    pmap = {(p.wallet.lower(), p.asset, p.market): p for p in positions}
    sel = {_w(i) for i in range(1, 6)}
    ladder_tmp = {"entry": 100.0, "member_notionals": {_w(1): 1_500_000.0}}
    old_exit = _make_ev(1, EventType.CLOSE, 15_000, 0, 96.0, now1 + 60_000, eid="oe", pid="p1-0")
    late_opp = _make_ev(4, EventType.OPEN, 0, -60_000, 96.0, now1 + 60_000 + 35 * 60_000, eid="lo")
    dec_ns, _, _ = evaluate_wallet_exit_policy(
        orig, ladder_tmp, events=[old_exit, late_opp], position_map=pmap,
        selected_wallets=sel, now_ms=now1 + 36 * 60_000, reference_price=96.0,
    )
    assert dec_ns is None

    # Simultaneous (within 30m): non-member $1.2M exit + two selected wallets open SHORT $3M + $2.5M = $5.5M.
    now2 = now1 + 120_000
    ev_exit = _make_ev(5, EventType.CLOSE, 12_000, 0, 95.0, now2 - 10_000, eid="fx")
    ev_opp1 = _make_ev(4, EventType.OPEN, 0, -31_579, 95.0, now2 - 5_000, eid="fo1")  # ~$3.0M
    ev_opp2 = _make_ev(5, EventType.OPEN, 0, -26_316, 95.0, now2 - 2_000, eid="fo2")  # ~$2.5M
    store.events_for_asset_since = lambda *a, **k: [ev_exit, ev_opp1, ev_opp2]
    # Also seed wallet 4's opposite position so flip entry picks it up.
    w4_pos = PositionState(
        wallet=_w(4), asset="BTC", market="PERP",
        signed_size=Decimal("-31579"), entry_price=Decimal("95"),
        mark_price=Decimal("95"), position_value=Decimal("3000005"),
        opened_at_ms=now2 - 5_000, updated_at_ms=now2 - 5_000, position_id="p4-short",
    )
    store.seed_snapshot(_w(4), [w4_pos], source_time_ms=now2 - 5_000)
    coord.bundle_loader = lambda _a: _bundle(95.0)
    res = coord.step(now_ms=now2, publication_ready=False)
    assert res["created_trades"] == 1

    old_after = store.get_aggregate_trade(orig["trade_id"])
    assert old_after["exit_reason"] == "WHALE_FLIP"
    assert old_after["status"] in {"CLOSED", "EXITED_WAITING_COHORT_FLAT"}

    open_after = store.list_aggregate_trades(statuses=("OPEN",))
    assert len(open_after) == 1
    flipped = open_after[0]
    assert flipped["direction"] == "SHORT"
    card = format_aggregate_trade_fa(flipped)
    assert "WHALE FLIP" in card and "چرخش نهنگ" in card


def test_channel_separator_asset_caching_grouping_retry_and_fallback(tmp_path):
    assert DEFAULT_SEPARATOR_STICKER_PATH.is_file()
    raw = DEFAULT_SEPARATOR_STICKER_PATH.read_bytes()
    assert raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"
    assert len(raw) < 20_000

    kv: dict[str, str] = {}
    helper = ChannelSeparatorHelper(
        kv_get=lambda k: kv.get(k, ""),
        kv_set=lambda k, v: kv.__setitem__(k, v),
    )

    class _Pub:
        token = "bot-tok"
        chat_id = "-1001"
        def __init__(self):
            self.calls = []
            self.fail_fid = False
            self.fail_all_stickers = False
        def send(self, text, **kw):
            self.calls.append(("msg", text, kw))
            return len(self.calls)
        def send_sticker(self, *, file_id="", sticker_bytes=b"", disable_notification=True, **_kw):
            if self.fail_all_stickers:
                raise RuntimeError("sticker blocked")
            if file_id and self.fail_fid:
                raise RuntimeError("wrong file identifier")
            self.calls.append(("sticker", file_id or f"bytes:{len(sticker_bytes)}", disable_notification))
            return len(self.calls), "FID_NEW" if not file_id else file_id

    pub = _Pub()
    # 1st post -> no separator.
    assert helper.maybe_send_before(pub, group_key="g1") is False
    pub.send("first")
    helper.mark_posted(pub.chat_id, "g1")
    # Same group -> no separator.
    assert helper.maybe_send_before(pub, group_key="g1") is False
    # 2nd distinct post -> uploads sticker silently & caches file_id.
    assert helper.maybe_send_before(pub, group_key="g2") is True
    assert pub.calls[-1][0] == "sticker" and pub.calls[-1][1].startswith("bytes:")
    assert pub.calls[-1][2] is True
    # Retry before mark_posted -> no duplicate separator!
    assert helper.maybe_send_before(pub, group_key="g2") is False
    pub.send("second")
    helper.mark_posted(pub.chat_id, "g2")
    # 3rd post -> reuses cached file_id!
    assert helper.maybe_send_before(pub, group_key="g3") is True
    assert pub.calls[-1] == ("sticker", "FID_NEW", True)
    helper.mark_posted(pub.chat_id, "g3")
    # Stale file_id -> re-uploads.
    pub.fail_fid = True
    assert helper.maybe_send_before(pub, group_key="g4") is True
    assert pub.calls[-1][1].startswith("bytes:")
    helper.mark_posted(pub.chat_id, "g4")
    # Sticker failure -> silent text fallback.
    pub.fail_all_stickers = True
    assert helper.maybe_send_before(pub, group_key="g5") is True
    assert pub.calls[-1] == ("msg", DEFAULT_SEPARATOR_TEXT, {"disable_notification": True})

    # Verify AggregateOutboxWorker integration (primary + details chart).
    store = SqlRadarStore(tmp_path / "sep.sqlite", use_postgres=False)
    pub2 = _Pub()
    pub2.chat_id = "-1002"
    helper2 = ChannelSeparatorHelper(persist=False)
    store.create_aggregate_outbox(
        kind="AGGREGATE", trade_id="t1", asset="BTC", market="PERP",
        direction="LONG", window_start_ms=100, payload_text="sig1", now_ms=100)
    store.create_aggregate_outbox(
        kind="AGGREGATE", trade_id="t2", asset="ETH", market="PERP",
        direction="LONG", window_start_ms=200, payload_text="sig2", now_ms=200)
    worker = AggregateOutboxWorker(store, pub2, separator=helper2)
    assert worker.deliver_once(now_ms=101)
    assert worker.deliver_once(now_ms=201)
    assert [c[0] for c in pub2.calls] == ["msg", "sticker", "msg"]


def test_activity_reports_route_to_dedicated_channel_while_details_stays(tmp_path):
    store = SqlRadarStore(tmp_path / "act_route.sqlite", use_postgres=False)

    class _Cap:
        def __init__(self, cid):
            self.chat_id = cid
            self.texts = []
            self.charts = []

        def send(self, text, **_kw):
            self.texts.append(text)
            return len(self.texts)

        def send_text(self, text, **_kw):
            self.texts.append(text)
            return len(self.texts)

        def send_chart(self, png, caption, **_kw):
            self.charts.append(caption)
            return len(self.charts)

    primary, details, reports = _Cap("-1001"), _Cap("-1002"), _Cap("-1003")
    store.create_aggregate_outbox(
        kind="ACTIVITY", trade_id="a1", asset="", market="ALL",
        direction="", window_start_ms=1000, payload_text="2h-report-page-1",
        destination="DETAILS", now_ms=1000)
    store.create_aggregate_outbox(
        kind="AGGREGATE", trade_id="t1", asset="BTC", market="PERP",
        direction="LONG", window_start_ms=1000, payload_text="details-note",
        destination="DETAILS", now_ms=1001)
    worker = AggregateOutboxWorker(store, primary, details=details, activity_reports=reports)
    assert worker.deliver_once(now_ms=1002)
    assert worker.deliver_once(now_ms=1003)
    assert reports.texts == ["2h-report-page-1"]
    assert details.texts == ["details-note"]
    assert primary.texts == []

    # Fallback: when activity_reports is None, ACTIVITY goes to details.
    store.create_aggregate_outbox(
        kind="ACTIVITY", trade_id="a2", asset="", market="ALL",
        direction="", window_start_ms=2000, payload_text="2h-fallback",
        destination="DETAILS", now_ms=2000)
    worker_fb = AggregateOutboxWorker(store, primary, details=details)
    assert worker_fb.deliver_once(now_ms=2001)
    assert details.texts == ["details-note", "2h-fallback"]

