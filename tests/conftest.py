# r61: the chart-diet flag is an OPERATIONS toggle (Railway diet), not a law.
# The suite verifies chart geometry laws — those tests run with charts ON.
# Settings is a frozen dataclass captured per-module, so the swap is a module
# attribute replace (auto-restored by monkeypatch/finally semantics here).
import dataclasses

import pytest


@pytest.fixture(autouse=True)
def _charts_on_for_law_tests(monkeypatch):
    # Existing formatter/geometry regressions prove that the reversible legacy
    # profile remains intact. Cost-saver tests opt in explicitly (or delete this
    # variable to prove the production default).
    monkeypatch.setenv("VIVA_DELIVERY_PROFILE", "LEGACY_FULL")
    # Wall-clock policy tests opt in explicitly with deterministic timestamps;
    # unrelated chart/message regressions must not depend on the hour pytest ran.
    monkeypatch.setenv("VIVA_SCORE10_WINDOW_ENABLED", "0")
    try:
        import bot.messages_v7 as _mv
        _prev = _mv.SETTINGS
        _mv.SETTINGS = dataclasses.replace(_prev, chart_enabled=True)
        yield
        _mv.SETTINGS = _prev
    except Exception:
        yield


@pytest.fixture(autouse=True, scope="session")
def _live_price_layer_offline():
    """The live-price/venue-probe layer must never touch real venues inside
    the suite (owner 2026-12-21).  Tests exercising that layer stub the venue
    functions themselves and opt back in with this env var."""
    import os
    os.environ["HYPERMANY_LIVE_PRICE_NET"] = "0"
    yield
    os.environ.pop("HYPERMANY_LIVE_PRICE_NET", None)
