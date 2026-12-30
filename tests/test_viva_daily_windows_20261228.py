"""Owner 2026-12-28: dashboard must separate the OVERALL results (from
2026-12-26 04:30 Tehran) from each rolling 24h calendar day
(06:00 Tehran → next 06:00), so per-day position count + win rate can
be audited against the overall curve without hunting day by day.

Positions belong to the day they OPENED (their close follows them).
"""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import viva_live

TEHRAN = ZoneInfo("Asia/Tehran")


def _ms(y, mo, d, h=0, mi=0):
    return int(datetime(y, mo, d, h, mi, tzinfo=TEHRAN).timestamp() * 1000)


# ── anchors / windows ──────────────────────────────────────────────────

def test_overall_anchor_is_system_start():
    assert viva_live._anchor_ms() == _ms(2026, 12, 26, 4, 30)
    assert "۲۶ دسامبر ۲۰۲۶" in viva_live._ANCHOR_LABEL
    assert "۰۴:۳۰" in viva_live._ANCHOR_LABEL


def test_daily_window_rolls_at_0600_tehran():
    # 05:59 Tehran still belongs to the previous day's window
    key, start, end = viva_live._daily_window(
        None, now_ms=_ms(2026, 12, 28, 5, 59))
    assert key == "2026-12-27"
    assert start == _ms(2026, 12, 27, 6, 0)
    assert end == _ms(2026, 12, 28, 6, 0)
    # 06:00 sharp opens the new day
    key, start, end = viva_live._daily_window(
        None, now_ms=_ms(2026, 12, 28, 6, 0))
    assert key == "2026-12-28"
    assert start == _ms(2026, 12, 28, 6, 0)
    assert end - start == 24 * 3_600_000


def test_daily_window_explicit_day_and_clamps():
    _k, start, end = viva_live._daily_window(
        "2026-12-27", now_ms=_ms(2026, 12, 30, 12, 0))
    assert start == _ms(2026, 12, 27, 6, 0)
    assert end == _ms(2026, 12, 28, 6, 0)
    # before the system start -> clamped to the first day
    key, _s, _e = viva_live._daily_window(
        "2026-12-01", now_ms=_ms(2026, 12, 30, 12, 0))
    assert key == "2026-12-26"
    # future -> clamped to the current window day
    key, _s, _e = viva_live._daily_window(
        "2027-01-15", now_ms=_ms(2026, 12, 30, 12, 0))
    assert key == "2026-12-30"
    # garbage -> current window
    key, _s, _e = viva_live._daily_window(
        "not-a-day", now_ms=_ms(2026, 12, 30, 5, 0))
    assert key == "2026-12-29"


# ── attribution by OPEN day ────────────────────────────────────────────

def _row(code, event, ts, **kw):
    r = {"code": code, "event": event, "ts_ms": ts, "lane": "scorer",
         "symbol": "TESTUSDT", "direction": "LONG"}
    r.update(kw)
    return r


def test_daily_rows_attribute_by_open_day():
    start, end = _ms(2026, 12, 28, 6, 0), _ms(2026, 12, 29, 6, 0)
    rows = [
        _row("A", "OPEN", start - 3_600_000),          # prev day open
        _row("A", "CLOSE", start + 7_200_000),         # closes in window
        _row("B", "OPEN", start + 3_600_000),          # this day open
        _row("B", "CLOSE", end + 18_000_000),          # closes next day
        _row("C", "CLOSE", start + 10_800_000),        # orphan close here
    ]
    got = viva_live._daily_rows(rows, start, end)
    pairs = [(r["code"], r["event"]) for r in got]
    # STRICT (owner 2026-12-28): only positions OPENED in the window --
    # A's close inside the window does NOT leak in, and the orphan
    # close C (no open in the loaded rows) belongs to an earlier day.
    assert pairs == [("B", "OPEN"), ("B", "CLOSE")]


def test_combined_stats_merges():
    a = {"total": 3, "closed": 2, "open": 1, "wins": 1, "losses": 1,
         "gross_profit": 10.0, "gross_loss": -4.0, "net": 6.0}
    b = {"total": 1, "closed": 1, "open": 0, "wins": 1, "losses": 0,
         "gross_profit": 5.0, "gross_loss": 0.0, "net": 5.0}
    m = viva_live._combined_stats(a, b)
    assert m["total"] == 4 and m["closed"] == 3 and m["wins"] == 2
    assert abs(m["winrate"] - 200.0 / 3) < 1e-9
    assert m["net"] == 11.0


# ── payload integration ────────────────────────────────────────────────

def _fake_rows():
    start = _ms(2026, 12, 28, 6, 0)
    return [
        _row("V1", "OPEN", start - 86_400_000),
        _row("V1", "CLOSE", start - 80_000_000,
             reason="CLOSED_TP3", extra={"pnl_usd": 12.0}),
        _row("V2", "OPEN", start + 3_600_000),
        _row("V2", "CLOSE", start + 7_200_000,
             reason="CLOSED_TP3", extra={"pnl_usd": 20.0}),
        _row("V3", "OPEN", start + 5_000_000),
        _row("V3", "CLOSE", start + 9_000_000,
             reason="CLOSED_SL", extra={"pnl_usd": -10.0}),
    ]


def test_build_state_daily_block(monkeypatch):
    import smart_money.outcome_log as ol

    all_rows = _fake_rows()

    def fake_load(since_ms=0):
        return [r for r in all_rows if r["ts_ms"] >= (since_ms or 0)]

    monkeypatch.setattr(ol, "load_outcomes", fake_load)
    monkeypatch.setattr("database.bot_kv.get_json", lambda *a, **k: {})
    # freeze the clock at noon Tehran on the 28th (window day = 28th)
    noon_s = _ms(2026, 12, 28, 12, 0) / 1000.0
    monkeypatch.setattr(viva_live.time, "time", lambda: noon_s)
    state = viva_live._build_state(live=False, day="2026-12-28")
    daily = state["daily"]
    assert daily["day"] == "2026-12-28"
    assert daily["start_ms"] == _ms(2026, 12, 28, 6, 0)
    assert daily["end_ms"] == _ms(2026, 12, 29, 6, 0)
    assert daily["min_day"] == "2026-12-26"
    comb = daily["combined"]
    assert comb["total"] == 2 and comb["closed"] == 2
    assert comb["wins"] == 1 and comb["winrate"] == 50.0
    assert comb["net"] == 10.0
    assert [c["code"] for c in daily["closes"]] == ["V3", "V2"]
    # overall anchor stats still count ALL THREE positions (both
    # dashboards read the same log; daily is a slice, not a copy).
    assert state["stats_anchor"]["vsm"]["total"] == 3


def test_spa_has_daily_page_and_home_card():
    page = viva_live._PAGE
    assert 'data-view="daily"' in page
    assert 'id="daily-open"' in page
    assert 'id="home-daily"' in page
    assert "function renderDaily" in page
    assert "function loadDaily" in page
    assert "روز قبل" in page and "روز بعد" in page
    assert "از ۲۶ دسامبر ۰۴:۳۰" in page
    # Owner 2026-12-28: 30 numbered day-keys + drawer entry; lane pages
    # show the calendar-day card, not the rolling 24h one.
    assert 'id="daily-keys"' in page
    assert "نتایج روزانه (۲۴ ساعته)" in page
    assert "امروز از ۶ صبح تهران" in page
    assert "۲۴ ساعت اخیر · ⚡ VSM" not in page
    assert "خطا در به‌روزرسانی داشبورد" in page
    # Owner 2026-12-29 daily-freeze hardening: section-isolated tail
    # renders (a VIP-section throw must never freeze the daily page),
    # 06:00-rollover today-follow, and null-guards for stale DOMs.
    assert "try{renderVip(d);}catch(e){}" in page
    assert "DAILY_FOLLOW||d.daily.day===DAILY_DAY" in page
    assert "DAILY_FOLLOW=!!dy.is_today" in page
    assert "if(!el)return;" in page
    assert "if(!$('nv-spot'))return;" in page


def test_daily_payload_late_close_stays_on_open_day(monkeypatch):
    # Owner 2026-12-29 (05:55 Tehran, minutes before the 06:00 roll):
    # positions belonging to a day keep their results ON THAT DAY no
    # matter when they close -- a position opened on the 28th, closed
    # on the 29th, must show in the 28th's dedicated dashboard (and
    # the NEXT day must not inherit it), while the overall dashboard
    # always includes every close.
    import smart_money.outcome_log as ol

    all_rows = [
        _row("LATE", "OPEN", _ms(2026, 12, 28, 7, 0)),
        _row("LATE", "CLOSE", _ms(2026, 12, 29, 9, 0),
             reason="CLOSED_TP3", extra={"pnl_usd": 15.0}),
        _row("NEXT", "OPEN", _ms(2026, 12, 29, 7, 0)),
        _row("NEXT", "CLOSE", _ms(2026, 12, 29, 10, 0),
             reason="CLOSED_SL", extra={"pnl_usd": -5.0}),
        # still open, opened on the 28th: counts in the 28th's total
        _row("STILL", "OPEN", _ms(2026, 12, 28, 20, 0)),
    ]

    def fake_load(since_ms=0):
        return [r for r in all_rows if r["ts_ms"] >= (since_ms or 0)]

    monkeypatch.setattr(ol, "load_outcomes", fake_load)
    monkeypatch.setattr("database.bot_kv.get_json", lambda *a, **k: {})
    noon29 = _ms(2026, 12, 29, 12, 0) / 1000.0
    monkeypatch.setattr(viva_live.time, "time", lambda: noon29)

    s28 = viva_live._build_state(live=False, day="2026-12-28")
    comb28 = s28["daily"]["combined"]
    assert comb28["total"] == 2          # LATE + STILL opened on the 28th
    assert comb28["closed"] == 1         # LATE closed on the 29th -> here
    assert [c["code"] for c in s28["daily"]["closes"]] == ["LATE"]

    s29 = viva_live._build_state(live=False, day="2026-12-29")
    comb29 = s29["daily"]["combined"]
    assert comb29["total"] == 1
    assert [c["code"] for c in s29["daily"]["closes"]] == ["NEXT"]

    # overall dashboard counts every close regardless of day slicing
    assert s29["stats_anchor"]["vsm"]["closed"] == 2


def test_spa_day_navigation_month_off_by_one_fixed():
    # Owner 2026-12-29: day keys + prev/next "don't work".  Root cause
    # was JS Date.UTC month indexing: Date.UTC(...'2026-12-28'.split('-'))
    # treats 12 as January-2027, so every key landed a month ahead and
    # the backend clamped them all to today -- clicks redrew today.
    page = viva_live._PAGE
    assert "Date.UTC(p[0],p[1]-1,p[2])" in page
    assert "Date.UTC(...day.split" not in page
    assert "Date.UTC(...k.split" not in page


def test_spa_dayshift_behavioral_via_node():
    # Execute the page's own utcDay/dayShift in node (when available)
    # and pin the calendar math the keys + prev/next rely on.
    import re
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    page = viva_live._PAGE
    fns = []
    for name in ("utcDay", "dayShift"):
        m = re.search(rf"function {name}\([^)]*\)\{{.*?\}}", page, re.S)
        assert m, name
        fns.append(m.group(0))
    script = "\n".join(fns) + """
const cases=[
  ['2026-12-28',-1,'2026-12-27'],['2026-12-28',1,'2026-12-29'],
  ['2026-12-28',-29,'2026-11-29'],['2026-12-31',1,'2027-01-01'],
  ['2027-01-01',-1,'2026-12-31'],['2026-03-01',-1,'2026-02-28'],
  ['2026-01-31',1,'2026-02-01']];
let ok=true;
for(const [d,n,exp] of cases){
  const got=dayShift(d,n);
  if(got!==exp){ok=false;console.log('FAIL',d,n,'->',got,'expected',exp);}
}
console.log(ok?'ALL_OK':'FAILED');
"""
    out = subprocess.run([node, "-e", script], capture_output=True,
                         text=True, timeout=30)
    assert "ALL_OK" in out.stdout, out.stdout + out.stderr
