"""R99q43 — bounded retention and cross-service consumption guards."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace


def _schema(path: Path) -> None:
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
            """
        )


def _seed(path: Path) -> None:
    old = "2026-01-01 00:00:00"
    with sqlite3.connect(path) as c:
        # Public history is canonical and must survive.
        c.execute("INSERT INTO signals VALUES (?,?,?,?,?,?,?,?)",
                  ("published", old, 1, 1, old, "WIN", "CONFIRMED", old))
        c.execute("INSERT INTO active_signals VALUES (?)", ("published",))
        c.execute("INSERT INTO signal_symbol_locks VALUES (?,?)", ("BTCUSDT", old))
        # Only a candidate with a durable Telegram/policy closure is eligible.
        c.execute("INSERT INTO signal_candidates VALUES (?,?,?,?,?)",
                  ("candidate-old", "EXPIRED", old, old, old))
        c.execute("INSERT INTO signal_candidates VALUES (?,?,?,?,?)",
                  ("candidate-unclosed", "EXPIRED", old, old, ""))
        c.execute("INSERT INTO signal_public_code_registry VALUES (?,?,?)",
                  ("VIVA-ORPHAN", "missing", old))
        c.execute("INSERT INTO signal_telegram_events VALUES (?,?,?)",
                  ("missing", "APPROACH", old))
        c.execute("INSERT INTO bot_kv VALUES (?,?,?)", ("zrefine:missing:x", "{}", old))
        c.execute("INSERT INTO bot_kv VALUES (?,?,?)",
                  ("publication_hour_v1:2026-01-01T00:PINVAL:alert", "{}", old))
        # Canonical geometry stays attached to the public signal.
        c.execute("INSERT INTO bot_kv VALUES (?,?,?)",
                  ("render_identity:published", "{}", old))


def test_retention_defaults_to_inventory_only(tmp_path, monkeypatch):
    db = tmp_path / "state.db"
    _schema(db)
    _seed(db)
    monkeypatch.setenv("CANDIDATE_DB_BACKEND", "sqlite")
    monkeypatch.setenv("CANDIDATE_DB_PATH", str(db))

    from database.retention import run_retention
    report = run_retention(now=datetime(2026, 10, 24, tzinfo=timezone.utc))
    assert report["dry_run"] is True
    assert report["eligible_total"] >= 6
    assert report["deleted_total"] == 0
    with sqlite3.connect(db) as c:
        assert c.execute("SELECT COUNT(*) FROM active_signals").fetchone()[0] == 1
        assert c.execute("SELECT COUNT(*) FROM signals").fetchone()[0] == 1


def test_retention_apply_is_bounded_and_preserves_canonical_history(tmp_path, monkeypatch):
    db = tmp_path / "state.db"
    _schema(db)
    _seed(db)
    monkeypatch.setenv("CANDIDATE_DB_BACKEND", "sqlite")
    monkeypatch.setenv("CANDIDATE_DB_PATH", str(db))

    from database.retention import run_retention
    report = run_retention(dry_run=False, batch_limit=100,
                           now=datetime(2026, 10, 24, tzinfo=timezone.utc))
    assert report["deleted_total"] >= 6
    with sqlite3.connect(db) as c:
        assert c.execute("SELECT signal_id FROM signals").fetchall() == [("published",)]
        assert c.execute("SELECT COUNT(*) FROM active_signals").fetchone()[0] == 0
        assert c.execute("SELECT signal_id FROM signal_candidates").fetchall() == [
            ("candidate-unclosed",)
        ]
        assert c.execute("SELECT COUNT(*) FROM signal_symbol_locks").fetchone()[0] == 0
        assert c.execute("SELECT COUNT(*) FROM signal_public_code_registry").fetchone()[0] == 0
        assert c.execute("SELECT COUNT(*) FROM signal_telegram_events").fetchone()[0] == 0
        assert c.execute(
            "SELECT COUNT(*) FROM bot_kv WHERE key='render_identity:published'"
        ).fetchone()[0] == 1
        assert c.execute(
            "SELECT COUNT(*) FROM bot_kv WHERE key LIKE 'publication_hour_v1:%'"
        ).fetchone()[0] == 0


def test_candidate_package_merges_logical_lanes_sharing_one_chat(monkeypatch):
    import bot.messages_v7 as messages

    monkeypatch.setattr(messages, "CHAT_ID_EDUCATION", "same-chat")
    monkeypatch.setattr(messages, "CHAT_ID_EXECUTION", "same-chat")
    monkeypatch.setattr(messages, "CHAT_ID_ADMIN", "same-chat")
    monkeypatch.setattr(messages, "CHAT_ID_VIVA_SIGNALS", "")
    monkeypatch.setattr(messages, "_setup_chain_get", lambda _c: {"edu": 12, "pro": 22})
    candidate = SimpleNamespace(metadata={"education_message_id": 11,
                                          "approaching_message_id": 21})
    package = messages._candidate_message_package(candidate)
    assert set(package) == {"same-chat"}
    assert {11, 12, 21, 22}.issubset(set(package["same-chat"]))


def test_failed_telegram_lane_retains_receipts_for_retry(monkeypatch):
    import bot.messages_v7 as messages
    import database.candidate_store as store

    candidate = SimpleNamespace(signal_id="candidate-1", status="EDUCATIONAL",
                                metadata={"education_message_id": 101},
                                created_at="2026-10-24T00:00:00+00:00")
    monkeypatch.setattr(store, "candidate_status", lambda _sid: "EDUCATIONAL")
    monkeypatch.setattr(messages, "_candidate_message_package",
                        lambda _c: {"chat-a": [101], "chat-b": [201]})
    monkeypatch.setattr(messages, "delete_messages",
                        lambda chat, _ids: 1 if chat == "chat-a" else 0)
    outcome = messages.purge_unconfirmed_candidate_package(candidate, return_details=True)
    assert outcome == {"attempted": 2, "deleted": 1, "failed": 1}
    assert candidate.metadata["education_message_id"] == 101


def test_source_guards_cover_publication_and_polling_costs():
    main = Path("main.py").read_text(encoding="utf-8")
    web = Path("webapp_viva.py").read_text(encoding="utf-8")
    commands = Path("bot/commands.py").read_text(encoding="utf-8")

    # Expiry is settled without demanding prices/candles first.
    monitor = main.split("def monitor_candidates", 1)[1].split(
        "_EXECUTION_PUBLISH_LOCK", 1)[0]
    assert monitor.index("is_expired(candidate)") < monitor.index("_candidate_market_frames")

    # Registry minting occurs only after the open-zone/publish-score gates.
    scan = main.split("def run_discovery_scan", 1)[1].split("def run_spot_scan", 1)[0]
    assert scan.index('stats["open_zone_dup"]') < scan.index("reserve_public_code(candidate)")

    # App cards omit the two large unused evidence blobs and require publication.
    feed = web.split("_FEED_SQL", 1)[1].split("_STATE_CACHE", 1)[0]
    assert "entry_conditions" not in feed and "confirmations" not in feed
    published = web.split("_FEED_PUBLISHED", 1)[1].split("_FEED_SQL", 1)[0]
    assert "confirmation_sent" in published
    assert "last_checked_at" not in web.split("_VERSION_SQL", 1)[1].split(
        "_VERSION_CACHE", 1)[0]

    assert '"timeout": 25' in commands
    assert "requests.Session()" in commands
