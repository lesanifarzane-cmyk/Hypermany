"""VIVA round 3 (owner 2026-12-27):

- position chips show ONLY symbol + LONG/SHORT (live price + % move live
  on the full position card) in an equal 2-column grid that cannot
  overflow a narrow phone
- Macro page: key US indicators (NFP/CPI/PPI/PCE/sentiment/JOLTS) with
  next release in Tehran time, latest reading vs previous, analysis,
  and an Archive trail of older readings (zero live fetching)
- analytical quality gate: plan payout structure (rr_tp1 / leg-weighted
  EV) withholds bad-payout signals; two consecutive $ losses pause a
  symbol for 12h.  Diagnosis: ~64% win rate yet net-negative because the
  average loss was ~2.1x the average win under flat $100@20x sizing.
"""
from __future__ import annotations

from datetime import date


# ── quality gate: payout structure ───────────────────────────────────────

def test_quality_reject_for_rr_and_ev():
    from smart_money.vsm_albrox import quality_reject_for

    # Thresholds softened 2026-12-27 (owner: 0.75/1.10 suffocated VSM):
    # rr_tp1 < 0.55 or ev_r < 0.85 now withholds.
    # TP1 far too close vs the stop: rr 0.4 < 0.55 -> withheld
    reason, rr1, ev = quality_reject_for(100.0, [100.8, 106.0, 110.0], 2.0)
    assert reason == "RR_TP1_LOW" and abs(rr1 - 0.4) < 1e-9
    # healthy ladder: rr1 1.0, ev = .6*1 + .2*3 + .2*5 = 2.2 -> passes
    reason, rr1, ev = quality_reject_for(100.0, [102.0, 106.0, 110.0], 2.0)
    assert reason == "" and rr1 == 1.0 and abs(ev - 2.2) < 1e-9
    # rr1 passes (0.6) but the weighted ladder is too thin -> EV_LOW
    reason, rr1, ev = quality_reject_for(100.0, [101.2, 102.0, 102.4], 2.0)
    assert reason == "EV_LOW" and abs(ev - 0.80) < 1e-9
    # the old borderline ladder (rr 0.8 / ev 0.92) passes after softening
    reason, _, _ = quality_reject_for(100.0, [101.6, 102.0, 102.4], 2.0)
    assert reason == ""
    # SHORT side works off absolute distances
    reason, _, _ = quality_reject_for(100.0, [98.0, 94.0, 90.0], -2.0)
    assert reason == ""


def test_quality_reject_helper_reads_mm():
    from smart_money.vsm_albrox import quality_reject

    assert quality_reject({"mm": {"quality_reject": "EV_LOW"}}) == "EV_LOW"
    assert quality_reject({"quality_reject_vsm": "RR_TP1_LOW"}) == "RR_TP1_LOW"
    assert quality_reject({"mm": {"rr_tp1": 1.2}}) == ""
    assert quality_reject(None) == ""


# ── quality gate: loss-streak pause ──────────────────────────────────────

def test_loss_streak_pause_lifecycle():
    import smart_money.quality_gate as qg

    store: dict = {}
    gj = lambda k, d=None: store.get(k, d)  # noqa: E731

    def sj(k, v):
        store[k] = v
        return True

    kw = {"get_json": gj, "set_json": sj}
    # softened 2026-12-27: three consecutive $ losses pause (was two)
    qg.record_close("BTCUSDT", win=False, ts_ms=1_000, **kw)
    assert qg.pause_active("BTC", now_ms=2_000, get_json=gj) is False
    qg.record_close("BTCUSDT", win=False, ts_ms=2_000, **kw)
    assert qg.pause_active("BTC", now_ms=3_000, get_json=gj) is False
    qg.record_close("BTCUSDT", win=False, ts_ms=3_000, **kw)
    assert qg.pause_active("BTC", now_ms=4_000, get_json=gj) is True
    # expires after the 12h window
    assert qg.pause_active("BTC", now_ms=3_000 + qg.PAUSE_MS + 1,
                           get_json=gj) is False
    # a win resets the streak immediately
    qg.record_close("BTC", win=True, ts_ms=4_000, **kw)
    assert qg.pause_active("BTCUSDT", now_ms=5_000, get_json=gj) is False
    # other symbols unaffected
    assert qg.pause_active("ETH", now_ms=5_000, get_json=gj) is False


def test_record_outcome_feeds_quality_gate(tmp_path, monkeypatch):
    import smart_money.outcome_log as ol
    import smart_money.quality_gate as qg

    monkeypatch.setenv("HYPERMANY_OUTCOME_LOG", str(tmp_path / "out.jsonl"))
    calls: list = []
    monkeypatch.setattr(
        qg, "record_close",
        lambda sym, *, win, ts_ms=None, **kw: calls.append((sym, win)))

    ok = ol.record_outcome(lane="scorer", symbol="BTCUSDT", direction="LONG",
                           event="CLOSE", entry=100.0, exit_price=99.0,
                           code="C1", ts_ms=1_700_000_000_000)
    assert ok is True
    assert calls == [("BTCUSDT", False)]  # -1% LONG close = loss strike

    calls.clear()
    ol.record_outcome(lane="scorer", symbol="BTCUSDT", direction="LONG",
                      event="OPEN", entry=100.0, code="C2",
                      ts_ms=1_700_000_001_000)
    assert calls == []  # OPENs never touch the streak

    calls.clear()
    ol.record_outcome(lane="scorer", symbol="BTCUSDT", direction="LONG",
                      event="CLOSE", entry=0.0, exit_price=0.0, code="C3",
                      ts_ms=1_700_000_002_000)
    assert calls == []  # no priced PnL -> no strike (fail-safe)


# ── macro indicators ─────────────────────────────────────────────────────

def test_indicators_next_and_latest_dec27():
    from smart_money.macro_calendar import indicators_payload

    inds = {i["id"]: i for i in indicators_payload(date(2026, 12, 27))}
    assert set(inds) == {"nfp", "cpi", "ppi", "pce", "sentiment", "jolts"}
    # JOLTS (Jan 5) is the first release of 2027; EST -> 18:30 Tehran
    assert inds["jolts"]["next"]["date_iso"] == "2027-01-05"
    assert inds["jolts"]["next"]["tehran"] == "۱۸:۳۰"
    assert inds["nfp"]["next"]["date_iso"] == "2027-01-08"
    assert inds["nfp"]["next"]["tehran"] == "۱۷:۰۰"  # 08:30 ET in EST
    assert inds["cpi"]["next"]["date_iso"] == "2027-01-13"
    assert inds["ppi"]["next"]["date_iso"] == "2027-01-14"
    assert inds["pce"]["next"]["date_iso"] == "2027-01-28"
    # latest published readings (Nov 2026 prints)
    nfp_latest = inds["nfp"]["latest"]
    assert "نوامبر" in nfp_latest["period_fa"]
    m = {x["label"]: x for x in nfp_latest["metrics"]}
    assert m["تغییر اشتغال غیرکشاورزی"]["actual"] == "−6K"
    assert m["نرخ بیکاری"]["actual"] == "4.0%"
    cpi_m = {x["label"]: x for x in inds["cpi"]["latest"]["metrics"]}
    assert cpi_m["تورم سالانه (تیتر)"]["actual"] == "3.7%"
    pce_m = {x["label"]: x for x in inds["pce"]["latest"]["metrics"]}
    assert pce_m["PCE هسته (سالانه)"]["actual"] == "3.4%"
    assert pce_m["PCE هسته (سالانه)"]["prev"] == "3.3%"
    # every metric carries prev/forecast/actual (forecast "—" when the
    # consensus was not verified); verified forecasts are present
    for i in inds.values():
        for x in i["latest"]["metrics"]:
            assert {"label", "actual", "prev", "forecast"} <= set(x), (i["id"], x)
    assert m["تغییر اشتغال غیرکشاورزی"]["forecast"] == "+86K"
    ppi_m = {x["label"]: x for x in inds["ppi"]["latest"]["metrics"]}
    assert ppi_m["تورم تولیدکننده (سالانه)"]["forecast"] == "5.9%"
    # archive readings default forecast to "—"
    assert all(x["forecast"] == "—" for x in inds["nfp"]["archive"][0]["metrics"])
    assert inds["sentiment"]["latest"]["metrics"][0]["actual"] == "56.4"
    # every indicator carries at least one archived (older) reading
    for i in inds.values():
        assert len(i["archive"]) >= 1, i["id"]
        assert i["latest"]["analysis_fa"]


def test_indicators_dst_and_rollover():
    from smart_money.macro_calendar import indicators_payload

    # after US DST starts (Mar 14 2027): 08:30 ET -> 16:00 Tehran
    inds = {i["id"]: i for i in indicators_payload(date(2027, 3, 1))}
    assert inds["pce"]["next"]["date_iso"] == "2027-03-31"
    assert inds["pce"]["next"]["tehran"] == "۱۶:۰۰"
    # EST again in December: 17:00 Tehran
    inds = {i["id"]: i for i in indicators_payload(date(2027, 11, 20))}
    assert inds["nfp"]["next"]["date_iso"] == "2027-12-03"
    assert inds["nfp"]["next"]["tehran"] == "۱۷:۰۰"
    # exhausted schedule -> next is None (page shows a graceful note)
    inds = {i["id"]: i for i in indicators_payload(date(2027, 2, 20))}
    assert inds["sentiment"]["next"] is None


def test_macro_endpoint_carries_indicators(monkeypatch):
    from flask import Flask
    import viva_live

    monkeypatch.setenv("VIVA_WEB_ENABLED", "1")
    monkeypatch.setenv("VIVA_WEB_TOKEN", "sekret-token")
    monkeypatch.setenv("HYPERMANY_LIVE_PRICE_NET", "0")
    viva_live._CACHE.clear(); viva_live._CACHE.update({"live_at": 0.0, "live_data": None,
                             "static_at": 0.0, "static_data": None})
    app = Flask(__name__)
    assert viva_live.install_viva_live(app) is True
    c = app.test_client()
    c.post("/viva/login", data={"key": "sekret-token"})
    d = c.get("/viva/api/macro").get_json()
    ids = {i["id"] for i in d["indicators"]}
    assert ids == {"nfp", "cpi", "ppi", "pce", "sentiment", "jolts"}
    nfp = next(i for i in d["indicators"] if i["id"] == "nfp")
    assert nfp["next"]["date_iso"] >= "2026-12-27"
    assert nfp["latest"]["metrics"][0]["actual"] == "−6K"
    assert "آرشیو" in d["indicators_note_fa"]


def test_page_round3_markers(monkeypatch):
    from flask import Flask
    import viva_live

    monkeypatch.setenv("VIVA_WEB_ENABLED", "1")
    monkeypatch.setenv("VIVA_WEB_TOKEN", "sekret-token")
    monkeypatch.setenv("HYPERMANY_LIVE_PRICE_NET", "0")
    viva_live._CACHE.clear(); viva_live._CACHE.update({"live_at": 0.0, "live_data": None,
                             "static_at": 0.0, "static_data": None})
    app = Flask(__name__)
    viva_live.install_viva_live(app)
    c = app.test_client()
    c.post("/viva/login", data={"key": "sekret-token"})
    page = c.get("/viva/").get_data(as_text=True)
    # chips: equal 2-column grid, symbol + direction ONLY (no price/move)
    assert ".chips{display:grid;grid-template-columns:1fr 1fr" in page
    assert "${px}${mv}" not in page
    # hamburger drawer: the rtl off-canvas rule must not outrank .on
    # (specificity bug: html[dir=rtl] #drawer beat #drawer.on forever)
    assert 'html[dir="rtl"] #drawer{transform:translateX(105%)}' not in page
    assert "#drawer.on{transform:translateX(0)}" in page
    # live price + % move stay on the full position card
    assert "قیمت لحظه‌ای" in page
    # macro main page = calendar + data keys; each data opens its own
    # dedicated page (analysis/archive/forecast table live there)
    for needle in ('data-view="macro-item"', 'macro-back',
                   "برگشت به تقویم", "روی هر کلید بزنید",
                   "شاخص‌های کلیدی اقتصاد آمریکا", "renderMacroItem",
                   "پیش‌بینی", "آرشیو خوانش‌های قبلی",
                   "آخرین خوانش منتشرشده", "data-cd"):
        assert needle in page, needle
    assert 'data-mgo=' not in page


# ── quality round 2026-12-27: floor $750k + volume-agreement law ─────────

def _strong_sig(**over):
    sig = {
        "vol_24h_usd": 1_000_000.0,
        "buy_usd_5m": 9_000.0, "sell_usd_5m": 1_000.0,      # 90% buy, gross $10k
        "executed_buy_15m_usd": 8_000.0, "executed_sell_15m_usd": 2_000.0,
        "cvd_1h_usd": 20_000.0,                              # >> $5k floor at $1M
        "bid_5pct_usd": 5_000.0, "ask_5pct_usd": 4_000.0,
    }
    sig.update(over)
    return sig


def test_volume_agreement_law_strengthened():
    from smart_money.flow_engine import volume_confirmation_evidence as ev

    assert ev(_strong_sig(), direction="LONG") == (True, "")
    # bare majority (52%) no longer confirms — needs >= 55%
    ok, why = ev(_strong_sig(buy_usd_5m=5_200.0, sell_usd_5m=4_800.0),
                 direction="LONG")
    assert not ok and "(5m)" in why
    # sign-only CVD (+$100) no longer passes — magnitude floor applies
    ok, why = ev(_strong_sig(cvd_1h_usd=100.0), direction="LONG")
    assert not ok and "CVD" in why
    # thin gross executed volume is noise even at 90%
    ok, why = ev(_strong_sig(buy_usd_5m=900.0, sell_usd_5m=100.0),
                 direction="LONG")
    assert not ok and "thin" in why
    # 15m flow opposing the burst blocks confirmation
    ok, why = ev(_strong_sig(executed_buy_15m_usd=2_000.0,
                             executed_sell_15m_usd=8_000.0), direction="LONG")
    assert not ok and "(15m)" in why
    # depth must carry >= $500 on BOTH sides within 5%
    ok, why = ev(_strong_sig(ask_5pct_usd=100.0), direction="LONG")
    assert not ok and "depth" in why
    # SHORT mirror passes with sell-side evidence
    assert ev(_strong_sig(buy_usd_5m=1_000.0, sell_usd_5m=9_000.0,
                          executed_buy_15m_usd=2_000.0,
                          executed_sell_15m_usd=8_000.0,
                          cvd_1h_usd=-20_000.0), direction="SHORT") == (True, "")


def test_universe_floor_is_750k():
    from smart_money.flow_engine import FlowEngineConfig

    assert FlowEngineConfig().min_24h_quote_volume_usd == 750_000.0


def test_evaluate_tf_rejects_stop_inside_atr_floor(monkeypatch):
    """Owner 2026-12-28 stop-out audit: a structural stop closer than
    1.5xATR is inside one average bar range on volatile names — the TF
    must not qualify on the VSM path."""
    import smart_money.albrox as ax
    import smart_money.vsm_albrox as vx

    monkeypatch.setattr(ax, "_frame_atr", lambda frame: 2.0)
    monkeypatch.setattr(ax, "collect_target_zones",
                        lambda *a, **k: ([], []))
    monkeypatch.setattr(ax, "build_smart_money_ladder",
                        lambda *a, **k: ({"targets": [110.0]}, [], []))
    monkeypatch.setattr(ax, "_timeframe_structural_score",
                        lambda *a, **k: 1.0)
    # tight stop: risk 2.5 < 1.5 * ATR(2.0) = 3.0 -> TF rejected
    monkeypatch.setattr(ax, "find_structural_stop",
                        lambda *a, **k: (97.5, {"source": "X"}))
    assert vx._evaluate_tf({}, "1h", object(), 100.0, "LONG") is None
    # safe stop: risk 4.0 >= 3.0 -> TF qualifies
    monkeypatch.setattr(ax, "find_structural_stop",
                        lambda *a, **k: (96.0, {"source": "X"}))
    got = vx._evaluate_tf({}, "1h", object(), 100.0, "LONG")
    assert got is not None and got["stop"] == 96.0


def test_entry_feature_extra_snapshot():
    from smart_money.outcome_log import entry_feature_extra

    src = {"vol_24h_usd": 1_234_567.0, "executed_buy_15m_usd": 750.0,
           "executed_sell_15m_usd": 250.0, "buy_usd_5m": 900.0,
           "sell_usd_5m": 100.0, "cvd_1h_usd": 12_345.0, "vol_ratio": 3.5,
           "bid_5pct_usd": 5_000.0, "ask_5pct_usd": 4_000.0,
           "rr_tp1": 1.25, "ev_r": 2.2, "leverage": 15,
           "margin_usd": 32.14, "tf": "1h"}
    out = entry_feature_extra(src)
    assert out["vol_24h_usd"] == 1_234_567.0
    assert out["buy_share_15m"] == 0.75
    assert out["rr_tp1"] == 1.25 and out["leverage"] == 15
    assert out["tf"] == "1h"
    assert entry_feature_extra(None) == {}
    assert entry_feature_extra({}) == {}
