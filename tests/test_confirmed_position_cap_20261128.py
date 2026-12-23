"""Regression laws for the two-position execution cap (2026-11-28)."""
from __future__ import annotations

import os
import tempfile


def test_environment_cannot_widen_confirmed_position_cap(monkeypatch):
    from config import CONFIRMED_POSITION_CAP, Settings

    monkeypatch.setenv("MAX_SIGNALS_PER_SYMBOL_TRIGGER", "99")
    settings = Settings.from_env()
    assert CONFIRMED_POSITION_CAP == 2
    assert settings.max_signals_per_symbol_trigger == 2


def test_only_committed_confirmed_rows_consume_same_setup_seats():
    from database import db as legacy_db
    import database.repository_v7 as repo

    saved_path = legacy_db.DB_PATH
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    os.unlink(db_path)
    if legacy_db.USE_POSTGRES:
        # Production uses PostgreSQL, but this regression intentionally proves
        # the repository predicate on the isolated SQLite backend.
        return
    legacy_db.DB_PATH = db_path
    try:
        legacy_db.init_db()
        repo.init_v7_schema()
        p = legacy_db._ph()

        def add(signal_id: str, *, setup: str = "PINVAL", status: str,
                confirmed: bool, sent: bool):
            with legacy_db.db_cursor() as cursor:
                cursor.execute(
                    f"""INSERT INTO signals
                        (signal_id, symbol, trigger_timeframe, setup_code,
                         confirmed, confirmation_sent, status, result,
                         strategy_version, confirmed_at)
                        VALUES ({','.join([p] * 10)})""",
                    (signal_id, "BTCUSDT", "1h", setup, int(confirmed),
                     int(sent), status, "PENDING", repo.SETTINGS.strategy_version,
                     "2026-11-28 10:00:00" if confirmed else None),
                )

        # Any number of watches/ready/staged-unpublished rows consume no seat.
        add("WATCH-1", status="EDUCATIONAL", confirmed=False, sent=False)
        add("READY-1", status="APPROACHING", confirmed=False, sent=False)
        add("STAGED-1", status="AWAITING_PUBLICATION", confirmed=True, sent=False)
        assert repo.has_open_pre_tp1_signal("BTCUSDT", "1h", "PINVAL") is False

        add("CONF-1", status="CONFIRMED", confirmed=True, sent=True)
        assert repo.has_open_pre_tp1_signal("BTCUSDT", "1h", "PINVAL") is False

        # A confirmed neighbour setup has its own two seats.
        add("OTHER-1", setup="TLBREAK", status="CONFIRMED",
            confirmed=True, sent=True)
        assert repo.has_open_pre_tp1_signal("BTCUSDT", "1h", "PINVAL") is False

        add("CONF-2", status="CONFIRMED", confirmed=True, sent=True)
        assert repo.has_open_pre_tp1_signal("BTCUSDT", "1h", "PINVAL") is True
        assert repo.has_open_pre_tp1_signal("BTCUSDT", "1h", "TLBREAK") is False
    finally:
        legacy_db.DB_PATH = saved_path
        try:
            os.unlink(db_path)
        except OSError:
            pass
