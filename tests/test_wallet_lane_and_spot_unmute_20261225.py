"""Owner 2026-12-25 batch:
* wallet lane OFF by default (websocket/scans) with the top-50 hybrid
  structure ready (elite 10 live + REST-polled cohorts);
* spot silence fixes: ignition SPOT-lane fresh snapshots are wired in
  runtime (ttl), the SPOT selection floor is >=$500k/24h with no cap,
  and a violent 2h volume expansion counts as run evidence for the
  dist-from-low gate (two-day pumps must not stay invisible);
* ALBROX-only charts (ignite) are covered in test_volume_ignite.
Synthetic data only.
"""
from __future__ import annotations

import pytest

# ── config: wallet lane disabled + top-50 structure ──────────────────────

def test_wallet_lane_disabled_by_default_with_top50_structure(monkeypatch):
    for k in ("SMART_MONEY_WALLETS_ENABLED", "SMART_MONEY_WALLET_TOP_N",
              "SMART_MONEY_WALLET_POLL_COHORT_SIZE",
              "SMART_MONEY_WALLET_POLL_INTERVAL_SECONDS",
              "SMART_MONEY_WALLET_POLL_STAGGER_SECONDS"):
        monkeypatch.delenv(k, raising=False)
    from smart_money.config import SmartMoneyConfig
    cfg = SmartMoneyConfig.from_env()
    assert cfg.wallets_enabled is False
    assert cfg.wallet_top_n == 50
    assert cfg.live_wallet_limit == 10
    assert cfg.wallet_poll_cohort_size == 10
    assert cfg.wallet_poll_interval_seconds == 120
    assert cfg.wallet_poll_stagger_seconds == 30


def test_wallet_top_n_below_elite_is_validation_error():
    from smart_money.config import SmartMoneyConfig
    cfg = SmartMoneyConfig(enabled=True, wallets_enabled=True,
                           live_wallet_limit=10, wallet_top_n=5)
    errs = cfg.activation_errors()
    assert any("wallet_top_n" in e for e in errs)


def test_top50_selection_elite_plus_polled_cohorts():
    from smart_money.config import SmartMoneyConfig
    from smart_money.runtime import SmartMoneyRuntime

    rows = [{"wallet": f"0x{i:040d}", "rank_value": i,
             "baseline_complete": True} for i in range(1, 61)]

    class _Store:
        def list_wallets(self, selected_only=True):
            return list(rows)

    rt = SmartMoneyRuntime.__new__(SmartMoneyRuntime)
    rt.store = _Store()
    rt.config = SmartMoneyConfig(
        live_wallet_limit=10, wallet_top_n=50,
        wallet_poll_cohort_size=10)
    elite = rt._select_live_wallets()
    assert len(elite) == 10
    assert elite[0] == rows[0]["wallet"]
    polled = rt._select_polled_wallets()
    assert len(polled) == 40
    assert rows[0]["wallet"] not in polled
    assert polled[0] == rows[10]["wallet"]
    cohorts = rt._wallet_poll_cohorts()
    assert [len(c) for c in cohorts] == [10, 10, 10, 10]
    assert [w for c in cohorts for w in c] == polled


# ── spot: violent volume expansion bypasses dist-from-low (not price cap) ──

def _deals(buy_share=0.75):
    deals = []
    for i in range(24):
        qty = 1000 + i * 137
        deals.append({"price": 0.05 + i * 0.00001, "qty": qty,
                      "quote_usd": 0.05 * qty, "is_buy": False})
    total = sum(d["quote_usd"] for d in deals)
    acc = 0.0
    for d in sorted(deals, key=lambda d: -d["quote_usd"]):
        if acc >= total * buy_share:
            break
        d["is_buy"] = True
        acc += d["quote_usd"]
    return deals


def _depth():
    return {"bids": [(0.0499, 60_000), (0.0495, 80_000)],
            "asks": [(0.0501, 60_000), (0.0505, 80_000)]}


def _pumped_bars():
    """Price already +60% above the window low; last 2h bar explodes x8
    volume but 24h rate is only +10% (pump happened over two days)."""
    start = 1_797_200_000_000
    bars = []
    for i in range(29):
        t = start + i * 7_200_000
        px = 0.05 + i * 0.001  # drifts 0.050 -> 0.078
        bars.append({
            "open_time_ms": t, "close_time_ms": t + 7_200_000 - 1,
            "open": px, "high": px * 1.02, "low": px * 0.98,
            "close": px * 1.002, "volume_quote": 150_000.0,
        })
    t_last = start + 29 * 7_200_000
    bars.append({
        "open_time_ms": t_last, "close_time_ms": t_last + 7_200_000 - 1,
        "open": 0.078, "high": 0.086, "low": 0.077,
        "close": 0.085, "volume_quote": 1_200_000.0,
    })
    return bars, t_last + 7_200_000 + 1000


def test_two_day_pump_with_volume_explosion_is_not_hidden(monkeypatch):
    import smart_money.completed_volume as _cv
    monkeypatch.setattr(_cv, "completed_volume_ratios",
                        lambda *a, **k: {"ratio_5m": 2.0, "ratio_1m": 1.8})
    from smart_money.spot_hunter import SpotHunterConfig, score_ourbit_candidate
    bars, now_ms = _pumped_bars()
    sig = score_ourbit_candidate(
        "PUMP", bars,
        deals_loader=lambda _p: _deals(),
        depth_loader=lambda _p: _depth(),
        cfg=SpotHunterConfig(),
        now_ms=now_ms,
        rate_24h=0.10,  # below the +35% explosive-rate lane
    )
    assert sig is not None


def test_price_cap_still_binds_despite_volume_explosion(monkeypatch):
    import smart_money.completed_volume as _cv
    monkeypatch.setattr(_cv, "completed_volume_ratios",
                        lambda *a, **k: {"ratio_5m": 2.0, "ratio_1m": 1.8})
    from smart_money.spot_hunter import SpotHunterConfig, score_ourbit_candidate
    bars, now_ms = _pumped_bars()
    bars = [dict(b, open=b["open"] * 600, high=b["high"] * 600,
                 low=b["low"] * 600, close=b["close"] * 600) for b in bars]
    # ~$47-51 with 24h rate only +10% (not an explosive run): an explicit
    # $15 price cap still binds and the bypass must NOT engage.  (The
    # production default cap is 1e9 since the 2026-12-25 silence audit;
    # this scenario previously passed via the now-removed 65-pt score
    # gate -- score here is 62, shadow-counted below.)
    rj: dict[str, int] = {}
    sig = score_ourbit_candidate(
        "PUMP", bars,
        deals_loader=lambda _p: _deals(),
        depth_loader=lambda _p: _depth(),
        cfg=SpotHunterConfig(max_price_usd=15.0),
        now_ms=now_ms,
        rate_24h=0.10,
        rejects=rj,
    )
    assert sig is None and rj.get("price_cap", 0) >= 1
    # Same bars under the production (uncapped) config emit.
    # Owner 2026-12-29: the microstructure confluence bonuses (RVOL
    # percentile / delta momentum / close strength) now lift this
    # fixture from 62 to >=65, so the below-65 shadow no longer fires.
    rj2: dict[str, int] = {}
    sig2 = score_ourbit_candidate(
        "PUMP", bars,
        deals_loader=lambda _p: _deals(),
        depth_loader=lambda _p: _depth(),
        cfg=SpotHunterConfig(),
        now_ms=now_ms,
        rate_24h=0.10,
        rejects=rj2,
    )
    assert sig2 is not None and sig2.score >= 65
    assert rj2.get("shadow_score_below_min", 0) == 0


# ── ignition SPOT lane selection floor (>= $500k 24h, no cap) ─────────────

def test_ignite_spot_lane_requires_500k_24h_usd():
    import inspect
    import smart_money.volume_ignite as vi
    src = inspect.getsource(vi.IgnitionEngine._scan_5m)
    assert 'lane == "SPOT" and usd24 < 500_000.0' in src
