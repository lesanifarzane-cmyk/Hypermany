"""VIVA live dashboard (owner 2026-12-27).

Read-only web view over the data the system ALREADY produces -- futures
position states + spot cooldown states in ``bot_kv`` and the durable
``sm_outcome_events`` log.  No venue calls, no background loops, no new
service: the routes ride on the Flask/waitress app that already serves
/health in the same Railway container, and they only run while the
owner's browser tab is open (5s poll, paused when the tab is hidden).

Activation is deliberate and costs nothing until then:
``VIVA_WEB_ENABLED=1`` AND ``VIVA_WEB_TOKEN`` set in the environment.
With either missing the installer registers nothing (production
behavior is byte-identical to before).

Surfaces:
  GET  /viva            dashboard page (login form when unauthenticated)
  POST /viva/login      key -> httponly cookie
  GET  /viva/api/state  JSON snapshot: open futures/spot cards with
                        per-TP ticks, recent closes, anchored + 24h
                        lane stats (same cohort numbers as the bot).
"""
from __future__ import annotations

import hmac
import os
import threading
import time
from datetime import datetime, timezone
from typing import Any, Mapping

_ENABLED_VALUES = {"1", "true", "yes", "on"}
_COOKIE = "viva_key"
_CACHE_LOCK = threading.Lock()
_CACHE: dict[str, Any] = {"at": 0.0, "data": None}

_ANCHOR_LABEL = "۲۶ دسامبر ۲۰۲۶ · ۰۴:۳۰ تهران"


def _anchor_ms() -> int:
    """Same fixed stats anchor as the Telegram bot (2026-12-26 04:30
    Asia/Tehran = 01:00 UTC, Iran has no DST)."""
    try:
        from zoneinfo import ZoneInfo

        return int(datetime(2026, 12, 26, 4, 30,
                            tzinfo=ZoneInfo("Asia/Tehran")).timestamp() * 1000)
    except Exception:
        return int(datetime(2026, 12, 26, 1, 0,
                            tzinfo=timezone.utc).timestamp() * 1000)


def _enabled() -> bool:
    return str(os.getenv("VIVA_WEB_ENABLED") or "").strip().lower() in _ENABLED_VALUES


def _token() -> str:
    return str(os.getenv("VIVA_WEB_TOKEN") or "").strip()


def _cache_seconds() -> int:
    try:
        return max(2, min(30, int(os.getenv("VIVA_WEB_CACHE_SECONDS", "5") or 5)))
    except Exception:
        return 5


def _hit_labels(raw: Any) -> list[str]:
    out: list[str] = []
    for h in raw or ():
        if isinstance(h, (list, tuple)) and h:
            out.append(str(h[0]).upper())
        elif isinstance(h, str):
            out.append(h.upper())
        elif isinstance(h, Mapping):
            lbl = h.get("label") or h.get("tp") or ""
            if lbl:
                out.append(str(lbl).upper())
    return out


def _num(v: Any) -> float:
    try:
        return float(v or 0.0)
    except Exception:
        return 0.0


def _open_futures(get_json) -> list[dict[str, Any]]:
    cards: list[dict[str, Any]] = []
    try:
        codes = get_json("sm_flow:pos_index", []) or []
    except Exception:
        codes = []
    for code in list(codes):
        try:
            st = get_json(f"sm_flow:pos:{code}", {}) or {}
        except Exception:
            continue
        if not isinstance(st, Mapping) or str(st.get("status") or "") != "OPEN":
            continue
        cards.append({
            "code": str(st.get("code") or code),
            "symbol": str(st.get("symbol") or ""),
            "direction": str(st.get("direction") or ""),
            "lane": str(st.get("lane") or "scorer"),
            "entry": _num(st.get("entry")), "sl": _num(st.get("sl")),
            "tp1": _num(st.get("tp1")), "tp2": _num(st.get("tp2")),
            "tp3": _num(st.get("tp3")),
            "hits": _hit_labels(st.get("hits")),
            "opened_ms": int(st.get("opened_at_ms") or 0),
            "chat_id": str(st.get("chat_id") or ""),
            "msg_id": int(st.get("text_msg_id") or st.get("root_id") or 0),
        })
    cards.sort(key=lambda c: -c["opened_ms"])
    return cards


def _open_spot(get_json) -> list[dict[str, Any]]:
    cards: list[dict[str, Any]] = []
    try:
        state = get_json("sm_spot_hunter:state_v1", {}) or {}
    except Exception:
        state = {}
    cds = (state.get("cooldowns") or {}) if isinstance(state, Mapping) else {}
    if isinstance(cds, Mapping):
        for base, c in cds.items():
            if not isinstance(c, Mapping):
                continue
            if str(c.get("status") or "OPEN").upper() == "CLOSED":
                continue
            cards.append({
                "code": str(c.get("code") or ""),
                "symbol": f"{str(base).upper()}USDT",
                "direction": "LONG", "lane": "spot",
                "entry": _num(c.get("entry") or c.get("price")),
                "sl": _num(c.get("sl")),
                "tp1": _num(c.get("tp1")), "tp2": _num(c.get("tp2")),
                "tp3": _num(c.get("tp3")),
                "hits": _hit_labels(c.get("hits")),
                "opened_ms": int(c.get("ts") or c.get("first_ts") or 0),
                "chat_id": str(c.get("chat_id") or ""),
                "msg_id": int(c.get("msg_id") or c.get("last_msg_id") or 0),
            })
    cards.sort(key=lambda c: -c["opened_ms"])
    return cards


def _build_state() -> dict[str, Any]:
    from database.bot_kv import get_json
    from smart_money.outcome_log import (VSMS_LANES, VSM_LANES, cohort_stats,
                                         load_outcomes)

    now = int(time.time() * 1000)
    anchor = _anchor_ms()
    rows_anchor = load_outcomes(since_ms=anchor)
    rows_24h = load_outcomes(since_ms=now - 24 * 3_600_000)
    closes = [r for r in rows_anchor
              if str(r.get("event") or "").upper() == "CLOSE"]
    closes.sort(key=lambda r: -int(r.get("ts_ms") or 0))
    recent = []
    for r in closes[:40]:
        extra = r.get("extra") if isinstance(r.get("extra"), Mapping) else {}
        recent.append({
            "code": str(r.get("code") or ""),
            "lane": str(r.get("lane") or ""),
            "symbol": str(r.get("symbol") or ""),
            "direction": str(r.get("direction") or ""),
            "reason": str(r.get("reason") or ""),
            "pnl_usd": _num((extra or {}).get("pnl_usd")),
            "pnl_pct": _num(r.get("pnl_pct")),
            "hits": [str(h).upper() for h in ((extra or {}).get("hits") or ())],
            "ts_ms": int(r.get("ts_ms") or 0),
        })
    return {
        "now_ms": now,
        "anchor_ms": anchor,
        "anchor_label": _ANCHOR_LABEL,
        "open_futures": _open_futures(get_json),
        "open_spot": _open_spot(get_json),
        "recent_closed": recent,
        "stats_anchor": {
            "vsm": cohort_stats(rows_anchor, lanes=VSM_LANES,
                                margin=100.0, leverage=20),
            "vsms": cohort_stats(rows_anchor, lanes=VSMS_LANES,
                                 margin=100.0, leverage=1),
        },
        "stats_24h": {
            "vsm": cohort_stats(rows_24h, lanes=VSM_LANES,
                                margin=100.0, leverage=20),
            "vsms": cohort_stats(rows_24h, lanes=VSMS_LANES,
                                 margin=100.0, leverage=1),
        },
    }


def _state_cached() -> dict[str, Any]:
    now = time.monotonic()
    with _CACHE_LOCK:
        if _CACHE.get("data") is not None and \
                now - float(_CACHE.get("at") or 0.0) < _cache_seconds():
            return _CACHE["data"]
        fresh = _build_state()
        _CACHE.update({"at": now, "data": fresh})
        return fresh


_PAGE = r"""<!doctype html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>VIVA · داشبورد لایو معاملات</title>
<style>
:root{--bg:#0b0f17;--panel:#131a29;--panel2:#0f1626;--line:#22304d;--txt:#e8eefc;
--mut:#8ea3c8;--grn:#22c55e;--red:#ef4444;--amb:#f59e0b;--blu:#38bdf8;--pur:#a78bfa}
*{box-sizing:border-box}body{margin:0;background:radial-gradient(1200px 600px at 80% -10%,#16233d 0%,var(--bg) 55%);
color:var(--txt);font-family:Tahoma,'Segoe UI',sans-serif}
header{padding:18px 20px 6px;display:flex;flex-wrap:wrap;gap:10px;align-items:center;justify-content:space-between}
h1{font-size:20px;margin:0}h1 .v{color:var(--blu)}
.sub{color:var(--mut);font-size:12px;margin-top:4px}
.pill{display:inline-flex;align-items:center;gap:7px;background:var(--panel);border:1px solid var(--line);
border-radius:999px;padding:6px 12px;font-size:12px;color:var(--mut)}
.dot{width:9px;height:9px;border-radius:50%;background:var(--grn);animation:blink 1.1s infinite}
@keyframes blink{0%,100%{opacity:1;box-shadow:0 0 0 0 rgba(34,197,94,.5)}50%{opacity:.25;box-shadow:0 0 0 6px rgba(34,197,94,0)}}
main{padding:10px 20px 40px;max-width:1280px;margin:0 auto}
h2{font-size:15px;margin:22px 0 10px;color:var(--txt)}h2 .n{color:var(--mut);font-size:12px}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px}
.kpi{background:linear-gradient(180deg,var(--panel),var(--panel2));border:1px solid var(--line);
border-radius:14px;padding:12px 14px}
.kpi .t{color:var(--mut);font-size:12px;margin-bottom:6px}
.kpi .v{font-size:20px;font-weight:700;direction:ltr;text-align:right;font-family:Consolas,monospace}
.pos{color:var(--grn)}.neg{color:var(--red)}
.bar{height:8px;background:#0a101d;border:1px solid var(--line);border-radius:99px;overflow:hidden;margin-top:8px}
.bar i{display:block;height:100%;background:linear-gradient(90deg,var(--grn),#4ade80)}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:12px}
.card{background:linear-gradient(180deg,var(--panel),var(--panel2));border:1px solid var(--line);
border-radius:16px;padding:14px}
.card .top{display:flex;align-items:center;justify-content:space-between;gap:8px}
.sym{font-size:17px;font-weight:800;direction:ltr}
.chip{font-size:11px;padding:2px 9px;border-radius:99px;border:1px solid var(--line);color:var(--mut)}
.chip.long{color:#052e16;background:var(--grn);border-color:transparent;font-weight:700}
.chip.short{color:#fff;background:var(--red);border-color:transparent;font-weight:700}
.chip.vsm{color:var(--blu)}.chip.vsms{color:var(--pur)}
.live{display:inline-flex;align-items:center;gap:6px;color:var(--grn);font-size:11px;font-weight:700}
.code{color:var(--mut);font-size:11px;font-family:Consolas,monospace;direction:ltr;text-align:right;margin:6px 0 10px}
.lv{display:flex;justify-content:space-between;align-items:center;padding:6px 10px;border:1px solid var(--line);
border-radius:10px;margin-top:6px;background:#0a1220;font-family:Consolas,monospace;direction:ltr}
.lv .lb{font-size:12px;color:var(--mut);font-family:Tahoma,sans-serif}
.lv .pr{font-weight:700}
.lv.hit{border-color:#14532d;background:#052e16}
.lv.hit .pr{color:var(--grn)}
.lv .tk{color:var(--grn);font-weight:900;margin-left:6px}
.lv.sl-hit{border-color:#7f1d1d;background:#2a0a0a}.lv.sl-hit .pr{color:var(--red)}
.meta{display:flex;justify-content:space-between;color:var(--mut);font-size:11px;margin-top:10px}
table{width:100%;border-collapse:collapse;background:var(--panel);border:1px solid var(--line);
border-radius:14px;overflow:hidden;font-size:13px}
th,td{padding:9px 10px;border-bottom:1px solid var(--line);text-align:right}
th{color:var(--mut);font-size:12px;background:var(--panel2)}
td.num,th.num{direction:ltr;text-align:right;font-family:Consolas,monospace}
.badge{font-size:11px;padding:2px 8px;border-radius:99px;font-weight:700}
.b-win{background:#052e16;color:var(--grn)}.b-lose{background:#2a0a0a;color:var(--red)}
.empty{color:var(--mut);border:1px dashed var(--line);border-radius:14px;padding:22px;text-align:center}
.login{max-width:360px;margin:12vh auto;background:var(--panel);border:1px solid var(--line);
border-radius:18px;padding:26px;text-align:center}
.login input{width:100%;padding:11px;border-radius:10px;border:1px solid var(--line);
background:#0a1220;color:var(--txt);margin:14px 0 10px;text-align:center}
.login button{width:100%;padding:11px;border:0;border-radius:10px;background:var(--grn);
color:#052e16;font-weight:800;cursor:pointer;font-size:15px}
footer{color:var(--mut);font-size:11px;text-align:center;padding:8px}
</style>
</head>
<body>
<div id="login-view">
  <form class="login" method="post" action="/viva/login">
    <div style="font-size:22px;font-weight:900">VIVA <span style="color:var(--blu)">LIVE</span></div>
    <div style="color:var(--mut);font-size:12px;margin-top:6px">کلید ورود داشبورد معاملات</div>
    <input type="password" name="key" placeholder="VIVA_WEB_TOKEN" autocomplete="current-password">
    <button type="submit">ورود</button>
  </form>
</div>
<div id="dash" style="display:none">
<header>
  <div>
    <h1><span class="v">VIVA</span> · داشبورد لایو معاملات</h1>
    <div class="sub">کارت‌ها لحظه‌ای از استیت واقعی پوزیشن‌ها خوانده می‌شوند · تیک سبز یعنی آن TP زده شده است</div>
  </div>
  <div style="display:flex;gap:8px;flex-wrap:wrap">
    <span class="pill"><span class="dot"></span> LIVE</span>
    <span class="pill" id="clock">—</span>
    <span class="pill" id="anchor">—</span>
  </div>
</header>
<main>
  <h2>📊 آمار از <span id="anchor2">—</span> <span class="n">(همان اعداد بات، زنده)</span></h2>
  <div class="kpis" id="kpis-anchor"></div>
  <h2>🕐 گزارش ۲۴ ساعت اخیر <span class="n">(بدون نیاز به تلگرام)</span></h2>
  <div class="kpis" id="kpis-24h"></div>

  <h2>⚡ پوزیشن‌های باز فیوچرز <span class="n" id="nf"></span></h2>
  <div class="grid" id="open-futures"></div>
  <h2>💎 پوزیشن‌های باز اسپات <span class="n" id="ns"></span></h2>
  <div class="grid" id="open-spot"></div>

  <h2>🏁 بسته‌شده‌های اخیر <span class="n">(از پنجره‌ی لنگر)</span></h2>
  <div style="overflow-x:auto"><table>
    <thead><tr><th>نماد</th><th>لاین</th><th>کد</th><th>نتیجه</th><th class="num">PnL $</th><th class="num">PnL %</th><th>زمان بسته‌شدن</th></tr></thead>
    <tbody id="closed"></tbody>
  </table></div>
</main>
<footer>VIVA live · read-only از دیتابیس واقعی (KV + sm_outcome_events) · بدون چارت، بدون مصرف اضافه</footer>
</div>
<script>
const $=id=>document.getElementById(id);
const esc=s=>String(s==null?'':s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const fmtP=v=>{v=+v||0; if(!v) return '—'; const a=Math.abs(v);
  return a>=1000? v.toLocaleString('en-US',{maximumFractionDigits:2})
       : a>=1? v.toLocaleString('en-US',{maximumFractionDigits:4})
       : v.toPrecision(4);};
const fmt$=v=>{v=+v||0; return (v>0?'+':v<0?'-':'')+'$'+Math.abs(v).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2});};
const dur=ms=>{ms=Math.max(0,ms); const s=Math.floor(ms/1000),m=Math.floor(s/60),h=Math.floor(m/60),d=Math.floor(h/24);
  if(d>0) return d+' روز و '+(h%24)+' ساعت'; if(h>0) return h+' ساعت و '+(m%60)+' دقیقه';
  if(m>0) return m+' دقیقه'; return 'کمتر از یک دقیقه';};
const tstr=ms=>{try{return new Date(+ms).toLocaleString('fa-IR',{hour12:false});}catch(e){return '—';}};
const cls=v=>v>0?'pos':v<0?'neg':'';
function kpis(el,lanes,title){
  el.innerHTML=lanes.map(L=>{const s=L.st||{};
    const wr=(+s.winrate||0).toFixed(1);
    return `<div class="kpi"><div class="t">${title} · ${L.name}</div>
    <div class="v">${s.total||0} <span style="font-size:12px;color:var(--mut)">پوزیشن</span></div>
    <div style="display:flex;justify-content:space-between;margin-top:8px;font-size:12px;color:var(--mut)">
      <span>بسته: <b style="color:var(--txt)">${s.closed||0}</b></span>
      <span>باز: <b style="color:var(--txt)">${s.open||0}</b></span>
      <span>برد/باخت: <b style="color:var(--txt)">${s.wins||0}/${s.losses||0}</b></span></div>
    <div style="display:flex;justify-content:space-between;margin-top:6px;font-size:13px">
      <span>وین‌ریت <b class="pos" style="direction:ltr">${wr}%</b></span>
      <span class="${cls(s.net)}" style="font-weight:800;direction:ltr">${fmt$(s.net)}</span></div>
    <div class="bar"><i style="width:${Math.min(100,Math.max(0,+s.winrate||0))}%"></i></div>
    <div style="display:flex;justify-content:space-between;margin-top:6px;font-size:11px;color:var(--mut)">
      <span>سود ناخالص <span class="pos" style="direction:ltr">${fmt$(s.gross_profit)}</span></span>
      <span>ضرر ناخالص <span class="neg" style="direction:ltr">${fmt$(s.gross_loss)}</span></span></div>
    </div>`;}).join('');
}
function card(c,now){
  const hits=new Set((c.hits||[]).map(x=>String(x).toUpperCase()));
  const lv=(lb,pr,key)=>{const hit=hits.has(key);
    return `<div class="lv${hit?' hit':''}"><span class="lb">${lb}${hit?'<span class="tk">✓</span>':''}</span><span class="pr">${fmtP(pr)}</span></div>`;};
  const dir=c.direction==='SHORT'
    ? '<span class="chip short">SHORT 🔴</span>' : '<span class="chip long">LONG 🟢</span>';
  const laneChip=c.lane==='spot' ? '<span class="chip vsms">VSMS اسپات</span>'
    : (c.lane==='ignite_vsm' ? '<span class="chip vsm">VSM · Ignite</span>' : '<span class="chip vsm">VSM</span>');
  return `<div class="card">
    <div class="top"><span class="sym">${esc(c.symbol)}</span>
      <span style="display:flex;gap:6px;align-items:center">${laneChip}${dir}</span></div>
    <div class="code">${esc(c.code||'—')}</div>
    <div class="lv"><span class="lb">🎯 Entry</span><span class="pr">${fmtP(c.entry)}</span></div>
    <div class="lv"><span class="lb">⭕ SL</span><span class="pr" style="color:var(--red)">${fmtP(c.sl)}</span></div>
    ${lv('TP1',c.tp1,'TP1')}${lv('TP2',c.tp2,'TP2')}${lv('TP3',c.tp3,'TP3')}
    <div class="meta"><span class="live"><span class="dot"></span> LIVE · در حال مانیتور</span>
    <span>⏱ ${dur(now-(+c.opened_ms||now))} · از ${tstr(c.opened_ms)}</span></div>
  </div>`;
}
function render(d){
  $('dash').style.display=''; $('login-view').style.display='none';
  $('anchor').textContent='لنگر آمار: '+d.anchor_label;
  $('anchor2').textContent=d.anchor_label;
  kpis($('kpis-anchor'),[{name:'⚡ VSM فیوچرز',st:d.stats_anchor.vsm},{name:'💎 VSMS اسپات',st:d.stats_anchor.vsms}],'از لنگر');
  kpis($('kpis-24h'),[{name:'⚡ VSM فیوچرز',st:d.stats_24h.vsm},{name:'💎 VSMS اسپات',st:d.stats_24h.vsms}],'۲۴ ساعت اخیر');
  const now=+d.now_ms||Date.now();
  $('nf').textContent='('+ (d.open_futures||[]).length +' باز)';
  $('ns').textContent='('+ (d.open_spot||[]).length +' باز)';
  $('open-futures').innerHTML=(d.open_futures||[]).map(c=>card(c,now)).join('')
    || '<div class="empty">پوزیشن باز فیوچرز ثبت نشده است</div>';
  $('open-spot').innerHTML=(d.open_spot||[]).map(c=>card(c,now)).join('')
    || '<div class="empty">پوزیشن باز اسپات ثبت نشده است</div>';
  $('closed').innerHTML=(d.recent_closed||[]).map(r=>{
    const win=(+r.pnl_usd)>0 || /TP3|TRAIL|WIN/.test(r.reason||'');
    const htxt=(r.hits&&r.hits.length)? ' · '+r.hits.join('،') : '';
    return `<tr><td style="direction:ltr;text-align:right;font-weight:700">${esc(r.symbol)}</td>
    <td>${esc(r.lane)}</td><td style="direction:ltr;text-align:right;font-family:Consolas,monospace;font-size:11px">${esc(r.code)}</td>
    <td><span class="badge ${win?'b-win':'b-lose'}">${win?'برد ✓':'باخت'}${htxt}</span></td>
    <td class="num ${cls(r.pnl_usd)}" style="font-weight:800">${fmt$(r.pnl_usd)}</td>
    <td class="num ${cls(r.pnl_pct)}">${(+(r.pnl_pct||0)).toFixed(2)}%</td>
    <td>${tstr(r.ts_ms)}</td></tr>`;}).join('')
    || '<tr><td colspan="7" style="text-align:center;color:var(--mut)">بسته‌شده‌ای در پنجره‌ی لنگر ثبت نشده است</td></tr>';
  $('clock').textContent=tstr(now)+' تهران';
}
async function poll(){
  if(document.hidden) return;
  try{
    const r=await fetch('/viva/api/state',{headers:{'Accept':'application/json'}});
    if(r.status===401){$('login-view').style.display='';$('dash').style.display='none';return;}
    if(!r.ok) return;
    render(await r.json());
  }catch(e){}
}
poll(); setInterval(poll,5000);
</script>
</body>
</html>
"""


def install_viva_live(app) -> bool:
    """Register /viva routes when explicitly enabled + token configured."""
    if not _enabled() or not _token():
        return False
    from flask import jsonify, make_response, request

    def _authorized() -> bool:
        tok = _token()
        if not tok:
            return False
        given = (request.headers.get("X-Viva-Key") or ""
                 or request.args.get("key") or ""
                 or request.cookies.get(_COOKIE) or "")
        return bool(given) and hmac.compare_digest(str(given), tok)

    def _login_page():
        return make_response(_PAGE)

    @app.route("/", methods=["GET"])
    def _viva_root():
        # Opening the bare domain lands on the dashboard instead of a
        # bare Flask 404 (owner 2026-12-27 first-run confusion).
        from flask import redirect

        return redirect("/viva", code=302)

    @app.route("/viva", methods=["GET"])
    @app.route("/viva/", methods=["GET"])
    def _viva_page():
        if _authorized():
            if request.args.get("key"):
                resp = make_response(_PAGE)
                resp.set_cookie(_COOKIE, _token(), httponly=True,
                                samesite="Lax", max_age=30 * 86400)
                return resp
            return make_response(_PAGE)
        return _login_page()

    @app.route("/viva/login", methods=["POST"])
    def _viva_login():
        key = str(request.form.get("key") or "")
        if key and hmac.compare_digest(key, _token()):
            resp = make_response(_PAGE)
            resp.set_cookie(_COOKIE, _token(), httponly=True,
                            samesite="Lax", max_age=30 * 86400)
            return resp
        return _login_page(), 401

    @app.route("/viva/api/state", methods=["GET"])
    def _viva_state():
        if not _authorized():
            return jsonify({"error": "unauthorized"}), 401
        try:
            return jsonify(_state_cached())
        except Exception as exc:  # never leak internals to the page
            return jsonify({"error": "state_unavailable",
                            "detail": str(exc)[:120]}), 503

    return True
