"""Per-signal outcome log + weekly calibration summary (owner 2026-12-25).

Every published signal records an OPEN event; every position close
(TP3 / trailing win / emergency / zone exit / stop) records a CLOSE
event tagged with lane + direction.  ``weekly_summary`` aggregates the
last N days per lane x direction -- counts by close reason, win rate
and mean PnL% -- so thresholds are calibrated from REAL results and
the scorer-vs-ignite quality comparison is data, not opinion.

Storage is an append-only JSONL file (``HYPERMANY_OUTCOME_LOG`` env or
``data/outcomes.jsonl``).  Recording never raises: logging must never
break a signal path.
"""
from __future__ import annotations

import json
import logging
import os
import statistics
import threading
import time
from typing import Any, Mapping, Optional

logger = logging.getLogger(__name__)


def outcome_log_path() -> str:
    return os.environ.get("HYPERMANY_OUTCOME_LOG") or os.path.join(
        "data", "outcomes.jsonl")



# ── Owner 2026-12-27: durable Postgres mirror ─────────────────────────
# Root cause of the "closed = 1" bot stats: the JSONL file lives inside
# the Railway container filesystem and DIES on every redeploy, while
# position states (bot_kv) live in Postgres and survive.  Stats read
# the file, so after each deploy only post-boot events existed:
# opens since boot counted, closes from before the boot were lost.
# Every record now ALSO lands in ``sm_outcome_events`` (same durable
# Postgres/SQLite backend as the candidate store); ``load_outcomes``
# reads DB + JSONL merged/deduplicated.  Recording never raises.
_OUTCOME_DB_LOCK = threading.Lock()
_OUTCOME_DB_STATE = {"ready": False, "failed_at": 0.0}


def _ensure_outcome_table(conn) -> None:
    if _OUTCOME_DB_STATE["ready"]:
        return
    with _OUTCOME_DB_LOCK:
        if _OUTCOME_DB_STATE["ready"]:
            return
        failed_at = float(_OUTCOME_DB_STATE.get("failed_at") or 0.0)
        if failed_at and time.monotonic() - failed_at < 300.0:
            raise RuntimeError("outcome db ddl recently failed")
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS sm_outcome_events ("
                " ts_ms BIGINT NOT NULL, lane TEXT, symbol TEXT,"
                " direction TEXT, event TEXT, entry DOUBLE PRECISION,"
                " exit_price DOUBLE PRECISION, reason TEXT, code TEXT,"
                " pnl_pct DOUBLE PRECISION, extra TEXT)")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_sm_outcome_ts"
                " ON sm_outcome_events(ts_ms)")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_sm_outcome_lane_ts"
                " ON sm_outcome_events(lane, ts_ms)")
            _OUTCOME_DB_STATE["ready"] = True
        except Exception:
            _OUTCOME_DB_STATE["failed_at"] = time.monotonic()
            raise


def _db_mirror_enabled() -> bool:
    """Mirror gate (owner 2026-12-27 CI isolation): durable mirroring
    runs on the Postgres backend (production) or when explicitly opted
    in via ``HYPERMANY_OUTCOME_DB=1``.  The local SQLite fallback file
    is shared across the whole test suite, so mirroring there would
    leak rows between unrelated tests; production is Postgres, where
    this is unconditionally on."""
    if str(os.getenv("HYPERMANY_OUTCOME_DB") or "").strip().lower() in {
            "1", "true", "yes", "on"}:
        return True
    try:
        from database.candidate_store import _use_pg

        return bool(_use_pg())
    except Exception:
        return False


def _log_mirror_failure(exc: BaseException | None) -> None:
    """Rate-limited warning for a lost mirror write.  The mirror stays
    best-effort (a DB blip must never break a signal path), but silent
    loss is what hid 95 orphan closes during the Dec 26-28 deploy
    churn (owner 2026-12-30 diag) -- failures must be VISIBLE."""
    try:
        now = time.monotonic()
        last = float(_OUTCOME_DB_STATE.get("mirror_fail_log_at") or 0.0)
        if now - last < 60.0:
            return
        _OUTCOME_DB_STATE["mirror_fail_log_at"] = now
        logger.warning(
            "outcome_db_mirror_failed error=%s",
            f"{type(exc).__name__}: {exc}"[:200] if exc else "?")
    except Exception:
        pass


def _db_append(rec: Mapping[str, Any]) -> None:
    """Best-effort durable mirror of one record.  Never raises.

    One immediate retry absorbs transient pooler/connection blips;
    a persistent failure is logged (rate-limited) and left for the
    hourly outcome reconciliation to repair from durable KV state
    (owner 2026-12-30 hardening)."""
    if not _db_mirror_enabled():
        return
    extra = rec.get("extra")
    try:
        params = (int(rec.get("ts_ms") or 0), str(rec.get("lane") or ""),
                  str(rec.get("symbol") or ""),
                  str(rec.get("direction") or ""),
                  str(rec.get("event") or ""), float(rec.get("entry") or 0.0),
                  float(rec.get("exit_price") or 0.0),
                  str(rec.get("reason") or ""), str(rec.get("code") or ""),
                  rec.get("pnl_pct"),
                  json.dumps(extra, ensure_ascii=False) if extra else None)
    except Exception as exc:  # unserializable extra: nothing to mirror
        _log_mirror_failure(exc)
        return
    last_exc: Exception | None = None
    for _attempt in (1, 2):
        try:
            from database.candidate_store import _connection

            with _connection() as conn:
                _ensure_outcome_table(conn)
                conn.execute(
                    "INSERT INTO sm_outcome_events"
                    " (ts_ms, lane, symbol, direction, event, entry,"
                    "  exit_price, reason, code, pnl_pct, extra)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    params)
            return
        except Exception as exc:  # noqa: BLE001 - mirror never raises
            last_exc = exc
    _log_mirror_failure(last_exc)


def _db_load(since_ms: int) -> list[dict[str, Any]]:
    if not _db_mirror_enabled():
        return []
    from database.candidate_store import _connection

    with _connection() as conn:
        _ensure_outcome_table(conn)
        cur = conn.execute(
            "SELECT ts_ms, lane, symbol, direction, event, entry,"
            " exit_price, reason, code, pnl_pct, extra"
            " FROM sm_outcome_events WHERE ts_ms >= ?"
            " ORDER BY ts_ms ASC",
            (int(since_ms or 0),))
        rows = cur.fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        d = dict(row)
        ex = d.pop("extra", None)
        if ex:
            try:
                d["extra"] = json.loads(ex)
            except Exception:
                pass
        if d.get("pnl_pct") is None:
            d.pop("pnl_pct", None)
        out.append(d)
    return out


def record_outcome(*, lane: str, symbol: str, direction: str, event: str,
                   entry: float = 0.0, exit_price: float = 0.0,
                   reason: str = "", code: str = "",
                   ts_ms: Optional[int] = None,
                   extra: Optional[Mapping[str, Any]] = None) -> bool:
    """Append one OPEN/CLOSE event.  Returns True when written."""
    try:
        entry_f = float(entry or 0.0)
        exit_f = float(exit_price or 0.0)
        rec: dict[str, Any] = {
            "ts_ms": int(ts_ms or int(time.time() * 1000)),
            "lane": str(lane or "?"),
            "symbol": str(symbol or "").upper(),
            "direction": str(direction or "").upper(),
            "event": str(event or "").upper(),
            "entry": entry_f,
            "exit_price": exit_f,
            "reason": str(reason or ""),
            "code": str(code or ""),
        }
        if entry_f > 0 and exit_f > 0 and rec["direction"] in {"LONG", "SHORT"}:
            move = (exit_f - entry_f) / entry_f * 100.0
            if rec["direction"] == "SHORT":
                move = -move
            rec["pnl_pct"] = round(move, 4)
        if extra:
            rec["extra"] = {str(k): v for k, v in dict(extra).items()}
        path = outcome_log_path()
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        _trim_if_oversized(path)
        _db_append(rec)  # durable mirror (owner 2026-12-27)
        if rec["event"] == "CLOSE" and (
                "pnl_pct" in rec
                or (isinstance(rec.get("extra"), dict)
                    and "pnl_usd" in rec["extra"])):
            # Quality gate feed (owner 2026-12-27): every close updates
            # the per-symbol loss streak that can pause new signals.
            try:
                from smart_money.quality_gate import record_close as _q_record

                _q_record(rec["symbol"],
                          win=(_row_pnl_usd(rec, 100.0, 20.0) > 0),
                          ts_ms=rec["ts_ms"])
            except Exception:
                pass
        return True
    except Exception:
        return False


def entry_feature_extra(src: Any) -> dict[str, Any]:
    """Entry-time feature snapshot stored on OPEN rows (owner 2026-12-27
    quality round) so loser profiling can correlate outcomes with the
    conditions at entry: 24h turnover, executed splits, CVD, depth,
    plan payout structure and sizing.  Only present fields are kept."""
    if not isinstance(src, Mapping):
        return {}

    def _f(*keys: str) -> float | None:
        for k in keys:
            v = src.get(k)
            if v is not None:
                try:
                    return float(v)
                except Exception:
                    continue
        return None

    out: dict[str, Any] = {}
    vol24 = _f("vol_24h_usd", "vol24_usd")
    if vol24 is not None:
        out["vol_24h_usd"] = round(vol24, 2)
    buy15 = _f("executed_buy_15m_usd", "buy_usd_15m")
    sell15 = _f("executed_sell_15m_usd", "sell_usd_15m")
    if buy15 is not None and sell15 is not None and (buy15 + sell15) > 0:
        out["buy_share_15m"] = round(buy15 / (buy15 + sell15), 4)
    for key in ("buy_usd_5m", "sell_usd_5m", "cvd_1h_usd", "vol_ratio",
                "bid_5pct_usd", "ask_5pct_usd", "rr_tp1", "ev_r",
                "margin_usd", "stop_frac", "risk_usd",
                # Legality evidence (owner 2026-12-28): candle pattern
                # flags + last-bar strength at entry.
                "candle_engulfing", "candle_opp_engulfing",
                "candle_pin_bar", "candle_doji", "candle_compressed",
                "candle_body_atr"):
        v = _f(key)
        if v is not None:
            out[key] = round(v, 4) if key == "ev_r" else round(v, 2)
    lev = _f("leverage")
    if lev is not None:
        out["leverage"] = int(lev)
    # Owner VIP lane (2026-12-29): the tag that separates VIP stats
    # from the normal lanes in the dashboard -- written ONLY when the
    # position was opened as VIP (absence = normal lane, forever).
    if src.get("vip"):
        out["vip"] = True
    tf = str(src.get("albrox_tf") or src.get("tf") or "")
    if tf:
        out["tf"] = tf
    # Legality strings (owner 2026-12-28): trend state + last-candle
    # direction at entry, for the loser profiler's by_trend/by_candle cuts.
    for key in ("trend_state", "candle_last_dir"):
        v = str(src.get(key) or "")
        if v:
            out[key] = v
    return out


_MAX_LOG_BYTES = 8 * 1024 * 1024
_KEEP_TAIL_LINES = 4000


def _trim_if_oversized(path: str) -> None:
    """Railway hygiene (owner 2026-12-26 audit): the append-only log must
    never grow without bound inside the container (disk + full-file reads
    in ``load_outcomes``).  Past 8MB keep only the newest 4000 lines."""
    try:
        if os.path.getsize(path) <= _MAX_LOG_BYTES:
            return
        with open(path, encoding="utf-8") as fh:
            lines = fh.readlines()
        tail = lines[-_KEEP_TAIL_LINES:]
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.writelines(tail)
        os.replace(tmp, path)
    except Exception:
        pass


_WIN_REASONS = {"CLOSED_TP3", "CLOSED_WIN_TRAIL", "CLOSED_WIN_TRAIL_TP2",
                "CLOSED_WIN_EMERGENCY",
                # Protective floor (owner 2026-12-28): profit-locked /
                # floor exits are wins by construction (still-profit
                # floor) even when the price-only pnl_pct is ~0.
                "CLOSED_PROFIT_LOCK", "CLOSED_FLOOR_TP1",
                "CLOSED_FLOOR_TP2"}


def _bucket(reason: str, pnl_pct: Optional[float]) -> str:
    r = str(reason or "").upper()
    if r in _WIN_REASONS:
        return "WIN"
    if r == "CLOSED_SL":
        return "SL"
    if r == "CLOSED_ZONE_EXIT":
        return "ZONE_EXIT"
    if "EMERGENCY" in r:
        return "EMERGENCY"
    return "OTHER"


def _is_win(bucket: str, pnl_pct: Optional[float]) -> bool:
    if bucket == "WIN":
        return True
    if bucket in {"ZONE_EXIT", "EMERGENCY", "OTHER"}:
        return pnl_pct is not None and pnl_pct > 0
    return False


def load_outcomes(*, since_ms: int = 0,
                  path: Optional[str] = None) -> list[dict[str, Any]]:
    """Read outcome events at/after ``since_ms``, oldest first.

    Durable-first (owner 2026-12-27): ``sm_outcome_events`` in Postgres
    survives redeploys; the JSONL file does not.  Both sources are
    merged and deduplicated on (ts, lane, code, event, symbol) so
    pre-mirror legacy rows keep counting without double-counting rows
    written to both.  An explicit ``path`` keeps JSONL-only semantics.
    """
    out: list[dict[str, Any]] = []
    seen: set[tuple] = set()

    def _key(r: Mapping[str, Any]) -> tuple:
        return (int(r.get("ts_ms") or 0), str(r.get("lane") or ""),
                str(r.get("code") or ""), str(r.get("event") or ""),
                str(r.get("symbol") or ""))

    def _add(r: dict[str, Any]) -> None:
        k = _key(r)
        if k in seen:
            return
        seen.add(k)
        out.append(r)

    if path is None:
        try:
            for r in _db_load(int(since_ms or 0)):
                _add(r)
        except Exception:
            pass
    try:
        with open(path or outcome_log_path(), encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                if isinstance(rec, Mapping) and int(rec.get("ts_ms") or 0) >= int(since_ms or 0):
                    _add(dict(rec))
    except Exception:
        pass
    out.sort(key=lambda r: int(r.get("ts_ms") or 0))
    return out

VSM_LANES = frozenset({"scorer", "ignite_vsm"})
VSMS_LANES = frozenset({"spot_hunter", "ignite_spot"})


def _row_pnl_usd(rec: Mapping[str, Any], margin: float,
                 leverage: float) -> float:
    """$ PnL of a CLOSE row: exact ``extra.pnl_usd`` when recorded (owner
    2026-12-26 onward), else margin x leverage x full-move % (legacy rows;
    partial-leg closes approximate)."""
    extra = rec.get("extra") if isinstance(rec.get("extra"), Mapping) else {}
    v = (extra or {}).get("pnl_usd")
    if v is not None:
        try:
            return float(v)
        except Exception:
            pass
    pct = rec.get("pnl_pct")
    if pct is None:
        return 0.0
    try:
        return float(margin) * float(leverage) * float(pct) / 100.0
    except Exception:
        return 0.0


def cohort_stats(rows: Any, *, lanes: Any, margin: float = 100.0,
                 leverage: float = 20) -> dict[str, Any]:
    """Owner 2026-12-26/27 bot stats: positions of ``lanes`` in the loaded
    window (caller passes rows since the cutoff).

    Pairing is FIFO per public code (owner 2026-12-27 fix): every OPEN
    is one position instance and each CLOSE settles the earliest
    unmatched OPEN of the same code -- legacy duplicate codes (pre-fix
    ignite labels) therefore still pair in order instead of collapsing
    to a single position.  A CLOSE whose OPEN predates the window (or
    was trimmed from the log) still counts as a closed position with
    its recorded PnL.  Spot repeat OPEN rows (``extra.repeat``) are
    continuations of the same position, never new ones.  Win/loss by
    the house rule (TP1-touch or positive money wins)."""
    lane_set = {str(x) for x in (lanes or ())}
    window = [r for r in (rows or ()) if isinstance(r, Mapping)
              and str(r.get("lane") or "") in lane_set
              and str(r.get("code") or "")]
    window.sort(key=lambda r: int(r.get("ts_ms") or 0))
    pending: dict[str, list[Any]] = {}
    closed_rows: list[Any] = []
    total = 0
    for r in window:
        ev = str(r.get("event") or "").upper()
        code = str(r.get("code") or "")
        if ev == "OPEN":
            extra = r.get("extra") if isinstance(r.get("extra"), Mapping) else {}
            if (extra or {}).get("repeat"):
                continue
            total += 1
            pending.setdefault(code, []).append(r)
        elif ev == "CLOSE":
            closed_rows.append(r)
            if pending.get(code):
                pending[code].pop(0)
            else:
                total += 1  # orphan close: opened before the window
    pnls = [_row_pnl_usd(r, margin, leverage) for r in closed_rows]
    wins = 0
    for r, p_ in zip(closed_rows, pnls):
        if _is_win(_bucket(r.get("reason"), r.get("pnl_pct")),
                   r.get("pnl_pct")) or p_ > 0:
            wins += 1
    gross_profit = sum(p_ for p_ in pnls if p_ > 0)
    gross_loss = sum(p_ for p_ in pnls if p_ < 0)
    return {
        "total": total,
        "closed": len(closed_rows),
        "open": total - len(closed_rows),
        "wins": wins,
        "losses": len(closed_rows) - wins,
        "winrate": (wins / len(closed_rows) * 100.0) if closed_rows else 0.0,
        "gross_profit": gross_profit,
        "gross_loss": gross_loss,
        "net": gross_profit + gross_loss,
    }

def weekly_summary(*, days: int = 7, now_ms: Optional[int] = None,
                   path: Optional[str] = None) -> str:
    """Per-lane/direction close statistics for the last ``days`` days."""
    now = int(now_ms or int(time.time() * 1000))
    since = now - int(days) * 86_400_000
    rows = load_outcomes(since_ms=since, path=path)
    opens: dict[str, int] = {}
    closes: dict[tuple[str, str], dict[str, Any]] = {}
    for rec in rows:
        lane = str(rec.get("lane") or "?")
        direction = str(rec.get("direction") or "?")
        if str(rec.get("event") or "").upper() == "OPEN":
            opens[lane] = opens.get(lane, 0) + 1
            continue
        if str(rec.get("event") or "").upper() != "CLOSE":
            continue
        pnl = rec.get("pnl_pct")
        pnl_f = float(pnl) if isinstance(pnl, (int, float)) else None
        bucket = _bucket(str(rec.get("reason") or ""), pnl_f)
        slot = closes.setdefault((lane, direction), {
            "buckets": {}, "wins": 0, "n": 0, "pnls": []})
        slot["buckets"][bucket] = slot["buckets"].get(bucket, 0) + 1
        slot["n"] += 1
        if _is_win(bucket, pnl_f):
            slot["wins"] += 1
        if pnl_f is not None:
            slot["pnls"].append(pnl_f)
    lines = [f"📊 <b>گزارش کالیبراسیون هفتگی ({int(days)} روز اخیر)</b>"]
    if not closes and not opens:
        lines.append("• هنوز دادهٔ نتیجه‌ای ثبت نشده است.")
        return "\n".join(lines)
    for lane in sorted(opens):
        lines.append(f"• بازشده‌ها ({lane}): <b>{opens[lane]}</b>")
    for (lane, direction), slot in sorted(closes.items()):
        n = int(slot["n"] or 0)
        win_pct = (slot["wins"] / n * 100.0) if n else 0.0
        avg_pnl = (statistics.fmean(slot["pnls"]) if slot["pnls"] else 0.0)
        parts = " · ".join(f"{k} {v}" for k, v in sorted(slot["buckets"].items()))
        lines.append(
            f"• {lane} {direction}: بسته‌شده <b>{n}</b> · برد "
            f"<b>{win_pct:.0f}٪</b> · میانگین سود/زیان "
            f"<b>{avg_pnl:+.2f}٪</b> ({parts})")
    return "\n".join(lines)
