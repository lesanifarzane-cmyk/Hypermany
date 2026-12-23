"""2026-12-23 regression: VSM runtime restore — Ourbit futures, guards, threads.

Covers the restored `_maybe_start_futures_flow` wiring (owner: restore VSM on
Ourbit futures rather than keep it dropped):
1. Missing chat/token → graceful skip (no worker, no exception).
2. Chat-collision with another dedicated channel → refused.
3. Missing config enable → skip.
"""
from __future__ import annotations

from types import SimpleNamespace


def _fake_runtime(**kw):
    calls = {"ping": 0, "worker": 0}

    class _Rt:
        def __init__(self):
            self.config = SimpleNamespace(
                futures_flow_enabled=kw.get("futures_flow_enabled", True),
                publication_paused=kw.get("publication_paused", False),
                futures_flow_chat_id=kw.get("futures_flow_chat_id", "-100"),
                futures_flow_bot_token=kw.get("futures_flow_bot_token", "tok"),
                futures_flow_interval_seconds=60,
                telegram_chat_id=kw.get("telegram_chat_id", ""),
                details_chat_id=kw.get("details_chat_id", ""),
                activity_reports_chat_id=kw.get("activity_reports_chat_id", ""),
                spot_hunter_chat_id=kw.get("spot_hunter_chat_id", ""),
                ourbit_innovation_chat_id=kw.get("ourbit_innovation_chat_id", ""),
            )
            self.store = SimpleNamespace(next_public_code=lambda _p: "VSM-T1")
            self.status = SimpleNamespace(last_error="", counters={})
            self.stop_event = SimpleNamespace(is_set=lambda: False, wait=lambda s: True)

        def _inc(self, name, amount=1):
            self.status.counters[name] = self.status.counters.get(name, 0) + amount

        def _start_worker(self, name, fn):
            calls["worker"] += 1

        def _send_one_shot_channel_ping(self, **kw2):
            calls["ping"] += 1
            return True

    rt = _Rt()
    return rt, calls


def test_missing_chat_and_token_skips_gracefully():
    from smart_money.runtime import SmartMoneyRuntime
    rt, calls = _fake_runtime(futures_flow_chat_id="", futures_flow_bot_token="")
    SmartMoneyRuntime._maybe_start_futures_flow(rt, None)
    assert calls["ping"] == 0
    assert calls["worker"] == 0


def test_chat_collision_is_refused():
    from smart_money.runtime import SmartMoneyRuntime
    rt, calls = _fake_runtime(telegram_chat_id="-100")
    SmartMoneyRuntime._maybe_start_futures_flow(rt, None)
    assert calls["worker"] == 0  # refused before any publisher/ping


def test_futures_flow_disabled_skips():
    from smart_money.runtime import SmartMoneyRuntime
    rt, calls = _fake_runtime(futures_flow_enabled=False)
    SmartMoneyRuntime._maybe_start_futures_flow(rt, None)
    assert calls["worker"] == 0


def test_publication_paused_skips():
    from smart_money.runtime import SmartMoneyRuntime
    rt, calls = _fake_runtime(publication_paused=True)
    SmartMoneyRuntime._maybe_start_futures_flow(rt, None)
    assert calls["worker"] == 0


def test_full_restore_path_starts_worker_with_fakes(monkeypatch):
    """Full restore path (fake publisher + fake kv): the worker must start."""
    from smart_money import runtime as rt_module

    started = []

    class _FakePublisher:
        def __init__(self, token, chat_id, *, label="channel"):
            self.chat_id = str(chat_id)
            self.token = str(token)

        def verify_can_post(self):
            return {"title": "Fake VSM Channel"}

        def send(self, text):
            return 4242

    class _FakeWorker:
        def __init__(self, **kw):
            self.kwargs = kw
            self.last_diag = {"sent": 0, "hits": 0}

        def step(self, *, publish=True):
            return 0

    monkeypatch.setattr(rt_module, "SimpleChannelPublisher", _FakePublisher)
    monkeypatch.setattr("smart_money.flow_engine.FlowEngineWorker", lambda **kw: _FakeWorker(**kw))
    monkeypatch.setattr("smart_money.flow_engine.fetch_ourbit_futures_metadata",
                        lambda: {"SOL": {"rank": 1, "class": "CRYPTO", "tags": []}})
    monkeypatch.setattr("database.bot_kv.get_json", lambda _k, default=None: default)
    monkeypatch.setattr("database.bot_kv.set_json", lambda _k, _v: None)

    class _Rt:
        def __init__(self):
            self.config = SimpleNamespace(
                futures_flow_enabled=True,
                publication_paused=False,
                futures_flow_chat_id="-999",
                futures_flow_bot_token="tok",
                futures_flow_interval_seconds=60,
                telegram_chat_id="",
                details_chat_id="",
                activity_reports_chat_id="",
                spot_hunter_chat_id="",
                ourbit_innovation_chat_id="",
            )
            self.store = SimpleNamespace(next_public_code=lambda _p: "VSM-T2")
            self.status = SimpleNamespace(last_error="", counters={})

            class _Stop:
                def wait(self, _s):
                    return True  # exit the loop immediately

                def is_set(self):
                    return False

            self.stop_event = _Stop()

        def _inc(self, name, amount=1):
            self.status.counters[name] = self.status.counters.get(name, 0) + amount

        def _start_worker(self, name, fn):
            started.append((name, fn))

        def _send_one_shot_channel_ping(self, **kw):
            return True

    rt = _Rt()
    rt_module.SmartMoneyRuntime._maybe_start_futures_flow(rt, None)
    assert len(started) == 1
    assert started[0][0] == "smart-money-futures-flow"
    # public name of the worker carries the futures flow marker
    assert "futures-flow" in started[0][0]
