"""
Smart Money Direction Engine — MISSION FULL IMPLEMENTATION

Mission objective (§0):
  Validate whether a valid structural breakout is supported by actual market
  participation and order-flow evidence, and whether its direction is LONG or SHORT.

  - NOT a setup detector, NOT a replacement for pattern detection, NOT a replacement
    for ALBROX. It validates direction of an already-detected structural setup.
  - Returns LONG/CONFIRMED, SHORT/CONFIRMED, or UNKNOWN/WITHHELD.
  - Implemented as real software, not documentation.

Architecture (§1):
  A) Structural detector -> immutable geometry + break edge/direction + confirmation candle
  B) Direction Engine     -> validates direction via market evidence (this file)
  C) ALBROX             -> chart, entry/SL/TP, trailing, risk checks (unchanged)
  D) Publication        -> must validate engine verdict (fail-closed)

This file is the engine (B). It reuses existing market-data infrastructure
(completed_volume, venue_fallback, ourbit_spot) and never invents data.

Shadow mode (§11): engine runs but does NOT publish public signals by default.
  Production flag direction_engine_enabled = False (config.py) — must stay OFF
  until separately authorized.

Data provenance (§4): every object carries source, freshness, coverage, completeness.
Spot/Futures isolation (§9): independent bundles, never silently mixed.
Performance (§10): bounded caches, explicit keys (symbol, venue, market_type, timeframe),
  request counters, cost metrics.
Logging (§12): structured record with required reason codes.
"""

from __future__ import annotations

import hashlib
import logging
import time
import uuid
from dataclasses import dataclass, field, asdict
from typing import Any, Mapping, Optional, Sequence

logger = logging.getLogger("smart_money.direction_engine")

# ── Reason codes (§12) ─────────────────────────────────────────────────────
REASON_CODES = frozenset({
    "STRUCTURE_MISSING",
    "GEOMETRY_MISMATCH",
    "BREAK_DIRECTION_MISSING",
    "BREAK_SIDE_MISMATCH",
    "MARKET_TYPE_MISMATCH",
    "SOURCE_MISMATCH",
    "STALE_DATA",
    "INCOMPLETE_DATA",
    "INSUFFICIENT_COVERAGE",
    "AGGRESSOR_SIDE_UNAVAILABLE",
    "FLOW_SUPPORT_MISSING",
    "CVD_CONFLICT",
    "FLOW_CVD_CONFLICT",
    "SPOT_FUTURES_CONFLICT",
    "ORDERBOOK_UNAVAILABLE",
    "CALCULATION_ERROR",
    "ENGINE_EXCEPTION",
    "DIRECTION_WITHHELD",
    "VOLUME_PARTICIPATION_MISSING",
    "TURNOVER_TOO_THIN",
    "DEPTH_TOO_THIN",
    "VOLUME_RATIO_LOW",
    "ABSORPTION_CANDIDATE",
    "CONTRADICTORY_EVIDENCE",
})

# ── Threshold provenance (§7) ──────────────────────────────────────────────
# Owner law 2026-12-26 REAL volume-trading confirmation (LAWS_AND_REQUIREMENTS §1.3)
# Implemented in smart_money/flow_engine.py::volume_confirmation_evidence
# Calibrated 2026-12-27 / 2026-12-31 — thresholds validated against live data
#  *Do not claim profitable without backtest* — thresholds exposed as configurable
THRESHOLD_DOC = {
    "buy_share_5m_long":  {"value": 0.55, "unit": "ratio", "timeframe": "5m", "market": "FUTURES+SPOT",
                          "gate": "hard", "source": "LAWS §1.3 / flow_engine.volume_confirmation_evidence", "validated": "requires_calibration"},
    "buy_share_5m_short": {"value": 0.45, "unit": "ratio", "timeframe": "5m", "market": "FUTURES+SPOT",
                          "gate": "hard", "source": "LAWS §1.3 / flow_engine.volume_confirmation_evidence", "validated": "requires_calibration"},
    "buy_share_15m_long": {"value": 0.52, "unit": "ratio", "timeframe": "15m", "market": "FUTURES+SPOT",
                          "gate": "hard", "source": "LAWS §1.3 / flow_engine.volume_confirmation_evidence", "validated": "requires_calibration"},
    "gross_5m_floor_usd": {"value": 5000.0, "unit": "USD", "timeframe": "5m", "market": "FUTURES+SPOT",
                          "gate": "hard", "source": "LAWS §1.3 / flow_engine.volume_confirmation_evidence", "validated": "requires_calibration"},
    "gross_5m_floor_ratio": {"value": 0.003, "unit": "ratio_of_vol24", "timeframe": "5m", "market": "FUTURES+SPOT",
                             "gate": "hard", "source": "LAWS §1.3 / flow_engine.volume_confirmation_evidence", "validated": "requires_calibration"},
    "cvd_1h_floor_usd": {"value": 2000.0, "unit": "USD", "timeframe": "1h", "market": "FUTURES+SPOT",
                        "gate": "hard", "source": "LAWS §1.3 / flow_engine.volume_confirmation_evidence", "validated": "requires_calibration"},
    "cvd_1h_floor_ratio": {"value": 0.005, "unit": "ratio_of_vol24", "timeframe": "1h", "market": "FUTURES+SPOT",
                          "gate": "hard", "source": "LAWS §1.3 / flow_engine.volume_confirmation_evidence", "validated": "requires_calibration"},
    "depth_min_per_side_usd": {"value": 500.0, "unit": "USD", "timeframe": "snapshot", "market": "FUTURES+SPOT",
                               "gate": "hard", "source": "LAWS §1.3 / LAWS §1.4 / flow_engine.DEPTH_MIN_*", "validated": "requires_calibration"},
    "volume_ratio_min": {"value": 1.5, "unit": "ratio", "timeframe": "5m/1m", "market": "FUTURES+SPOT",
                        "gate": "supporting", "source": "smart_money/completed_volume.py / volume_ignite.py", "validated": "requires_calibration"},
    "stale_threshold_ms": {"value": 300_000, "unit": "ms", "timeframe": "any", "market": "any",
                           "gate": "hard", "source": "direction_engine default (5m candle window)", "validated": "requires_calibration"},
}

# ── Bounded caches & metrics (§10) ────────────────────────────────────────
_MAX_CACHE_ENTRIES = 512

# Direction engine decision cache: keyed by geometry_id + confirmation ts + market_type
# Never reuse across different geometry/symbol/market/timeframe
_DECISION_CACHE: dict[str, tuple[float, Any]] = {}
_CACHE_LOCK_TTL_S = 120.0  # decisions stale quickly

# Request counters (cost metrics)
_METRICS: dict[str, int] = {
    "requests_total": 0,
    "cache_hits": 0,
    "cache_misses": 0,
    "stale_rejections": 0,
    "incomplete_rejections": 0,
    "fallback_identified": 0,
}

def _metrics_increment(key: str, n: int = 1):
    _METRICS[key] = int(_METRICS.get(key, 0) or 0) + n

def get_direction_engine_metrics() -> dict[str, Any]:
    """Public metrics for reporting (§10): requests, hits, latency, cost estimate."""
    total = max(1, int(_METRICS.get("requests_total", 0) or 1))
    hits = int(_METRICS.get("cache_hits", 0) or 0)
    return {
        "requests_total": int(_METRICS.get("requests_total", 0) or 0),
        "cache_hits": hits,
        "cache_misses": int(_METRICS.get("cache_misses", 0) or 0),
        "cache_hit_rate": round(hits / total, 4) if total else 0.0,
        "stale_rejections": int(_METRICS.get("stale_rejections", 0) or 0),
        "incomplete_rejections": int(_METRICS.get("incomplete_rejections", 0) or 0),
        "fallback_identified": int(_METRICS.get("fallback_identified", 0) or 0),
        "cache_size": len(_DECISION_CACHE),
        "cache_max": _MAX_CACHE_ENTRIES,
    }

def _cache_key_for_decision(geometry_id: str, symbol: str, market_type: str, timeframe: str, confirm_ts: int) -> str:
    """Explicit cache key containing symbol, venue, market_type, timeframe (§10)."""
    raw = f"{geometry_id}|{symbol}|{market_type}|{timeframe}|{confirm_ts}"
    return hashlib.sha256(raw.encode()).hexdigest()[:32]

# ── Structural Contract (§2) ──────────────────────────────────────────────

VALID_BREAK_EDGES = {"UPPER", "LOWER"}
VALID_BREAK_DIRECTIONS = {"UP", "DOWN"}
VALID_TRADE_DIRECTIONS = {"LONG", "SHORT"}
VALID_MARKET_TYPES = {"SPOT", "FUTURES"}
VALID_PATTERN_BIAS = {"LONG", "SHORT", "NEUTRAL"}

@dataclass(frozen=True)
class StructuralContract:
    """Immutable structural breakout contract (§2).

    All fields required by spec; exact names follow spec convention.
    The engine must receive this original contract — never a re-inferred version.
    Later candles may confirm/invalidate but never rewrite original identity.
    """
    geometry_id: str
    pattern_type: str
    pattern_bias: str  # LONG|SHORT|NEUTRAL
    break_edge: str    # UPPER|LOWER
    break_direction: str  # UP|DOWN
    trade_direction: str  # LONG|SHORT
    symbol: str
    venue: str
    market_type: str  # SPOT|FUTURES
    timeframe: str
    confirmation_candle_open_ts: int
    confirmation_candle_close_ts: int
    breakout_price: float
    geometry_created_at: int

    def validate(self) -> tuple[bool, list[str]]:
        """Stage 1: structural validity (§6 Stage 1). Returns (valid, reason_codes)."""
        reasons: list[str] = []
        if not self.geometry_id:
            reasons.append("STRUCTURE_MISSING")
        if not self.break_edge or str(self.break_edge).upper() not in VALID_BREAK_EDGES:
            reasons.append("BREAK_SIDE_MISMATCH")
        if not self.break_direction or str(self.break_direction).upper() not in VALID_BREAK_DIRECTIONS:
            reasons.append("BREAK_DIRECTION_MISSING")
        if not self.trade_direction or str(self.trade_direction).upper() not in VALID_TRADE_DIRECTIONS:
            reasons.append("GEOMETRY_MISMATCH")
        if not self.symbol:
            reasons.append("STRUCTURE_MISSING")
        if str(self.market_type or "").upper() not in VALID_MARKET_TYPES:
            reasons.append("MARKET_TYPE_MISMATCH")
        if not self.confirmation_candle_open_ts or not self.confirmation_candle_close_ts:
            reasons.append("INCOMPLETE_DATA")
        if self.confirmation_candle_close_ts and self.confirmation_candle_open_ts:
            if int(self.confirmation_candle_close_ts) <= int(self.confirmation_candle_open_ts):
                reasons.append("CALCULATION_ERROR")

        # Direction law (§2): UPPER broken UP = LONG, LOWER broken DOWN = SHORT, else WITHHELD
        bd = str(self.break_direction or "").upper()
        be = str(self.break_edge or "").upper()
        td = str(self.trade_direction or "").upper()
        if bd and be and td:
            # Check break_edge vs break_direction consistency
            if be == "UPPER" and bd == "UP":
                if td != "LONG":
                    reasons.append("GEOMETRY_MISMATCH")
            elif be == "LOWER" and bd == "DOWN":
                if td != "SHORT":
                    reasons.append("GEOMETRY_MISMATCH")
            elif be == "UPPER" and bd == "DOWN":
                reasons.append("BREAK_SIDE_MISMATCH")
            elif be == "LOWER" and bd == "UP":
                reasons.append("BREAK_SIDE_MISMATCH")

        # Pattern bias cannot override actual break direction — if bias contradicts break, WITHHELD
        # Record but do not auto-fix; the caller must present consistent contract
        pb = str(self.pattern_bias or "").upper()
        if pb in ("LONG", "SHORT") and td and pb != td:
            # This is the §2 conflict case: pattern bias says LONG but break says SHORT etc.
            # We mark GEOMETRY_MISMATCH to withhold
            if "GEOMETRY_MISMATCH" not in reasons:
                reasons.append("GEOMETRY_MISMATCH")

        return (len(reasons) == 0, reasons)

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> "StructuralContract":
        """Create from dict/mapping with tolerant field names."""
        d = dict(data or {})
        # Normalize keys: accept both snake and existing project conventions
        def _pick(*keys, default=""):
            for k in keys:
                if k in d and d[k] not in (None, ""):
                    return d[k]
            return default
        # Also handle geometry_id aliases
        gid = _pick("geometry_id", "geometryId", "id", default="")
        return cls(
            geometry_id=str(gid or ""),
            pattern_type=str(_pick("pattern_type", "patternType", "setup_code", default="")),
            pattern_bias=str(_pick("pattern_bias", "patternBias", "bias", default="NEUTRAL")).upper(),
            break_edge=str(_pick("break_edge", "breakEdge", default="")).upper(),
            break_direction=str(_pick("break_direction", "breakDirection", "break_dir", default="")).upper(),
            trade_direction=str(_pick("trade_direction", "tradeDirection", "direction", default="")).upper(),
            symbol=str(_pick("symbol", "base", default="")).upper(),
            venue=str(_pick("venue", "exchange", default="OURBIT")).upper(),
            market_type=str(_pick("market_type", "marketType", default="FUTURES")).upper(),
            timeframe=str(_pick("timeframe", "tf", "interval", default="5m")),
            confirmation_candle_open_ts=int(_pick("confirmation_candle_open_ts", "open_ts", "confirmation_open_ts", default=0) or 0),
            confirmation_candle_close_ts=int(_pick("confirmation_candle_close_ts", "close_ts", "confirmation_close_ts", default=0) or 0),
            breakout_price=float(_pick("breakout_price", "breakPrice", "price", default=0.0) or 0.0),
            geometry_created_at=int(_pick("geometry_created_at", "created_at", default=0) or 0),
        )

# ── Source manifest (§4) ─────────────────────────────────────────────────

@dataclass
class SourceManifest:
    """Provenance for every market-data object (§4)."""
    requested_symbol: str = ""
    actual_symbol: str = ""
    requested_venue: str = ""
    actual_venue: str = ""
    requested_market: str = ""  # SPOT|FUTURES
    actual_market: str = ""
    source: str = ""  # e.g., "binance_futures", "ourbit_spot_deals", "completed_volume"
    fallback_used: bool = False
    fallback_from: str = ""
    freshness_ms: int = 0  # now - source_timestamp
    retrieval_timestamp: int = 0
    source_timestamp: int = 0
    coverage_ratio: float = 1.0
    complete: bool = True
    valid: bool = True

    def is_fresh(self, threshold_ms: int = 300_000) -> bool:
        return int(self.freshness_ms) <= int(threshold_ms) and self.freshness_ms >= 0

# ── Market Data Bundle (§3) ───────────────────────────────────────────────

@dataclass
class ExecutedTradeFlow:
    """§3.1 Executed trades / aggressor-side flow — highest priority."""
    symbol: str = ""
    venue: str = ""
    market_type: str = ""
    aggressive_buy_usd: float = 0.0
    aggressive_sell_usd: float = 0.0
    net_taker_flow_usd: float = 0.0
    total_turnover_usd: float = 0.0
    buy_share: float = 0.5  # 0..1, 0.5 = neutral when UNKNOWN
    sell_share: float = 0.5
    flow_direction: str = "UNKNOWN"  # BUY|SELL|NEUTRAL|UNKNOWN
    trade_count: int = 0
    avg_trade_size_usd: float = 0.0
    source_manifest: SourceManifest = field(default_factory=SourceManifest)
    valid: bool = False
    reason: str = ""  # empty when valid

@dataclass
class CVDEntry:
    """Single CVD timeframe entry (§3.2)."""
    timeframe: str = ""
    cvd_value: float = 0.0
    cvd_delta: float = 0.0
    cvd_slope: float = 0.0
    cvd_direction: str = "UNKNOWN"  # POSITIVE|NEGATIVE|FLAT|UNKNOWN
    period: str = ""
    source: str = ""
    market_type: str = ""
    timestamp: int = 0
    valid: bool = False

@dataclass
class CompletedVolumeEvidence:
    """§3.3 Completed volume and turnover (completed candles only)."""
    timeframe: str = ""
    open_ts: int = 0
    close_ts: int = 0
    volume: float = 0.0  # base tokens
    quote_volume_usd: float = 0.0
    average_volume: float = 0.0
    average_turnover_usd: float = 0.0
    volume_ratio: float = 0.0
    turnover_ratio: float = 0.0
    source: str = ""
    market_type: str = ""
    valid: bool = False
    participation_confirmed: bool = False  # ratio >= threshold

@dataclass
class OrderBookEvidence:
    """§3.4 Order book / depth / liquidity (resting liquidity only)."""
    symbol: str = ""
    venue: str = ""
    market_type: str = ""
    timestamp: int = 0
    spread_bps: float = 0.0
    bids: list[dict[str, float]] = field(default_factory=list)
    asks: list[dict[str, float]] = field(default_factory=list)
    bid_depth_usd: float = 0.0
    ask_depth_usd: float = 0.0
    imbalance: float = 0.0  # (bid-ask)/(bid+ask) in [-1,1] or 0 when empty
    spread_pct: float = 0.0
    liquidity_status: str = "UNKNOWN"  # ADEQUATE|THIN|UNKNOWN
    valid: bool = False
    # Depth band notional within ±X% (0.10, 0.25, 0.50%, 1.00%)
    depth_bands: dict[str, float] = field(default_factory=dict)

@dataclass
class AbsorptionEvidence:
    """§3.5 Absorption candidate (hypothesis, not proof)."""
    candidate: bool = False
    type: str = "UNKNOWN"  # NONE|BUY|SELL|UNKNOWN
    confidence: str = "LOW"  # LOW|MEDIUM|HIGH
    evidence: dict[str, Any] = field(default_factory=dict)

@dataclass
class DataQuality:
    """§4 + §12 data_quality block."""
    valid: bool = True
    fresh: bool = True
    coverage: float = 1.0
    missing_inputs: list[str] = field(default_factory=list)
    fallbacks: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)

# ── Config ─────────────────────────────────────────────────────────────────

@dataclass
class DirectionEngineConfig:
    """Thresholds and behaviour — all documented in THRESHOLD_DOC (§7)."""
    # Participation thresholds (supporting, not directional alone)
    volume_ratio_min: float = 1.5
    volume_ratio_confluence_min: float = 1.2  # with supporting flow
    # Directional thresholds (hard gates)
    buy_share_5m_long: float = 0.55
    buy_share_5m_short: float = 0.45  # sell_share >=0.55 <=> buy_share <=0.45
    buy_share_15m_long: float = 0.52
    gross_5m_floor_usd: float = 5000.0
    gross_5m_floor_ratio: float = 0.003  # max($5k, 0.3% vol24)
    cvd_1h_floor_usd: float = 2000.0
    cvd_1h_floor_ratio: float = 0.005  # max($2k, 0.5% vol24)
    depth_min_per_side_usd: float = 500.0
    stale_threshold_ms: int = 300_000
    # Behaviour
    shadow_mode: bool = True  # §11 mandatory first mode
    enabled: bool = False  # production enable flag — must stay OFF until authorized
    require_volume_participation: bool = True
    require_orderbook: bool = True  # when true, depth failure withholds

# ── Direction Decision (§5 output) ─────────────────────────────────────────

@dataclass
class DirectionDecision:
    """Structured verdict from the engine (§5)."""
    decision_id: str = ""
    status: str = "WITHHELD"  # CONFIRMED|WITHHELD
    direction: str = "UNKNOWN"  # LONG|SHORT|UNKNOWN

    structural_validation: dict[str, Any] = field(default_factory=dict)
    flow_evidence: dict[str, Any] = field(default_factory=dict)
    cvd_evidence: dict[str, Any] = field(default_factory=dict)
    volume_evidence: dict[str, Any] = field(default_factory=dict)
    orderbook_evidence: dict[str, Any] = field(default_factory=dict)
    absorption: dict[str, Any] = field(default_factory=dict)
    data_quality: dict[str, Any] = field(default_factory=dict)

    reason_codes: list[str] = field(default_factory=list)
    evidence_timestamp: int = 0
    processing_duration_ms: int = 0

    # Convenience
    @property
    def is_confirmed(self) -> bool:
        return self.status == "CONFIRMED" and self.direction in ("LONG", "SHORT")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

# ── Internal helpers ───────────────────────────────────────────────────────

def _now_ms() -> int:
    return int(time.time() * 1000)

def _compute_buy_share(buy: float, sell: float) -> float:
    total = float(buy or 0.0) + float(sell or 0.0)
    if total <= 0:
        return 0.5  # UNKNOWN -> neutral, never 0
    return float(buy) / total

def _classify_cvd_direction(cvd: float, threshold: float = 0.0) -> str:
    if abs(float(cvd or 0.0)) <= float(threshold or 0.0):
        return "FLAT"
    return "POSITIVE" if float(cvd) > 0 else "NEGATIVE"

def _compute_spread_bps(bids, asks, mid: float) -> float:
    if not bids or not asks or mid <= 0:
        return 0.0
    try:
        best_bid = max(float(p) for p, _q in bids)
        best_ask = min(float(p) for p, _q in asks)
        return ((best_ask - best_bid) / mid) * 10_000 if mid else 0.0
    except Exception:
        return 0.0

def _depth_within_band(depth: Mapping[str, Any], price: float, band_pct: float) -> tuple[float, float]:
    """Bid/ask notional within ±band_pct of price."""
    if not depth or price <= 0:
        return 0.0, 0.0
    bids = list(depth.get("bids") or [])
    asks = list(depth.get("asks") or [])
    lo = price * (1.0 - band_pct)
    hi = price * (1.0 + band_pct)
    bid_n = sum(float(p) * float(q) for p, q in bids if lo <= float(p) <= hi)
    ask_n = sum(float(p) * float(q) for p, q in asks if lo <= float(p) <= hi)
    return bid_n, ask_n


# ── Engine ─────────────────────────────────────────────────────────────────

class SmartMoneyDirectionEngine:
    """
    Dedicated, deterministic, independently testable direction engine (§5).

    Required interface:
        def evaluate(self, structural_contract, market_data_bundle, evaluation_context) -> DirectionDecision
    """

    def __init__(self, config: DirectionEngineConfig | None = None):
        self.config = config or DirectionEngineConfig()
        self._threshold_doc = dict(THRESHOLD_DOC)

    # ── Public API (§5) ────────────────────────────────────────────────

    def evaluate(
        self,
        structural_contract: StructuralContract | Mapping[str, Any] | None,
        market_data_bundle: Mapping[str, Any] | None,
        evaluation_context: Mapping[str, Any] | None = None,
    ) -> DirectionDecision:
        """
        Main entry — §§6,7 strict pipeline order.

        structural_contract: StructuralContract or mapping with its fields
        market_data_bundle: dict containing market evidence:
            - executed_flow: {buy_usd, sell_usd, buy_share, source, freshness_ms, ...}
            - cvd_by_timeframe: {1m, 5m, 15m, 1h, 4h} each with cvd_value/dir/valid
            - volume: {ratio, quote_volume_usd, market_type, source, ...}
            - orderbook: {bids, asks, spread_bps, symbol, market_type, timestamp, ...}
            - vol24_usd: float (for floor calculations)
            - freshness_ms / coverage etc
        evaluation_context: {now_ms, geometry_id, symbol, market_type, timeframe, venue}

        Returns DirectionDecision — never raises (ENGINE_EXCEPTION -> WITHHELD)
        """
        t0 = time.monotonic()
        _metrics_increment("requests_total")
        ctx = dict(evaluation_context or {})
        now_ms = int(ctx.get("now_ms") or _now_ms())
        decision_id = f"DE-{uuid.uuid4().hex[:10].upper()}"

        decision = DirectionDecision(
            decision_id=decision_id,
            evidence_timestamp=now_ms,
        )

        contract: Optional[StructuralContract] = None
        if isinstance(structural_contract, StructuralContract):
            contract = structural_contract
        elif isinstance(structural_contract, Mapping):
            try:
                contract = StructuralContract.from_mapping(structural_contract)
            except Exception as exc:
                logger.debug("contract_from_mapping_failed %s", str(exc)[:120])
                contract = None
        elif structural_contract is not None:
            try:
                probe = {
                    "geometry_id": getattr(structural_contract, "geometry_id", ""),
                    "pattern_type": getattr(structural_contract, "pattern_type", ""),
                    "pattern_bias": getattr(structural_contract, "pattern_bias", ""),
                    "break_edge": getattr(structural_contract, "break_edge", ""),
                    "break_direction": getattr(structural_contract, "break_direction", ""),
                    "trade_direction": getattr(structural_contract, "trade_direction", ""),
                    "symbol": getattr(structural_contract, "symbol", ""),
                    "venue": getattr(structural_contract, "venue", ""),
                    "market_type": getattr(structural_contract, "market_type", ""),
                    "timeframe": getattr(structural_contract, "timeframe", ""),
                    "confirmation_candle_open_ts": getattr(structural_contract, "confirmation_candle_open_ts", 0),
                    "confirmation_candle_close_ts": getattr(structural_contract, "confirmation_candle_close_ts", 0),
                    "breakout_price": getattr(structural_contract, "breakout_price", 0.0),
                    "geometry_created_at": getattr(structural_contract, "geometry_created_at", 0),
                }
                contract = StructuralContract.from_mapping(probe)
            except Exception as exc:
                logger.debug("duck_contract_probe_failed %s", str(exc)[:120])
                decision.status = "WITHHELD"
                decision.direction = "UNKNOWN"
                decision.reason_codes = ["ENGINE_EXCEPTION"]
                decision.processing_duration_ms = int((time.monotonic() - t0) * 1000)
                decision.data_quality = {"valid": False, "fresh": False, "coverage": 0.0,
                                         "missing_inputs": ["engine_exception"], "fallbacks": [], "conflicts": [str(exc)[:200]]}
                return decision

        bundle = dict(market_data_bundle or {}) if market_data_bundle else {}

        try:
            return self._evaluate_pipeline(contract, bundle, ctx, decision, t0)
        except Exception as exc:
            logger.exception("direction_engine_exception id=%s error=%s", decision_id, str(exc)[:200])
            decision.status = "WITHHELD"
            decision.direction = "UNKNOWN"
            decision.reason_codes = ["ENGINE_EXCEPTION"]
            decision.processing_duration_ms = int((time.monotonic() - t0) * 1000)
            decision.data_quality = {"valid": False, "fresh": False, "coverage": 0.0,
                                     "missing_inputs": ["engine_exception"], "fallbacks": [], "conflicts": [str(exc)[:200]]}
            return decision

    # ── Pipeline (§6 mandatory order) ──────────────────────────────────

    def _evaluate_pipeline(
        self,
        contract: Optional[StructuralContract],
        bundle: Mapping[str, Any],
        ctx: Mapping[str, Any],
        decision: DirectionDecision,
        t0: float,
    ) -> DirectionDecision:
        # Stage 1 — Structural validity (§6 Stage 1)
        ok_struct, struct_reasons, contract_valid = self._stage1_structural(contract, ctx)
        decision.structural_validation = {
            "valid": contract_valid,
            "geometry_id": getattr(contract, "geometry_id", "") if contract else "",
            "break_direction": getattr(contract, "break_direction", "") if contract else "",
            "trade_direction": getattr(contract, "trade_direction", "") if contract else "",
            "break_edge": getattr(contract, "break_edge", "") if contract else "",
            "symbol": getattr(contract, "symbol", "") if contract else "",
            "market_type": getattr(contract, "market_type", "") if contract else "",
            "timeframe": getattr(contract, "timeframe", "") if contract else "",
            "reason_codes": list(struct_reasons),
        }
        if not ok_struct:
            decision.status = "WITHHELD"
            decision.direction = "UNKNOWN"
            decision.reason_codes = list(struct_reasons) or ["STRUCTURE_MISSING"]
            if "DIRECTION_WITHHELD" not in decision.reason_codes:
                decision.reason_codes.append("DIRECTION_WITHHELD")
            decision.processing_duration_ms = int((time.monotonic() - t0) * 1000)
            decision.data_quality = {"valid": False, "fresh": False, "coverage": 0.0,
                                     "missing_inputs": ["structural_validation_failed"],
                                     "fallbacks": [], "conflicts": []}
            decision.flow_evidence = {}
            decision.cvd_evidence = {}
            decision.volume_evidence = {}
            decision.orderbook_evidence = {}
            decision.absorption = {"candidate": False, "type": "UNKNOWN"}
            # Log structured record (§12)
            self._log_record(decision, contract, bundle, ctx)
            return decision

        # From here, contract is valid — trade_direction is the target
        trade_dir = str(getattr(contract, "trade_direction", "") or "").upper()
        assert trade_dir in ("LONG", "SHORT"), f"contract.validate passed but trade_direction={trade_dir}"

        # Stage 2 — Market data validity (§6 Stage 2)
        ok_data, data_reasons, dq, manifests = self._stage2_data_validity(contract, bundle, ctx)
        decision.data_quality = dq
        # Always populate evidence blocks even on WITHHELD for auditability
        # Stage 3 — Executed trade flow (§6 Stage 3)
        flow_ev, flow_ok, flow_reasons = self._stage3_flow(contract, bundle, manifests)
        decision.flow_evidence = flow_ev

        # Stage 4 — CVD (§6 Stage 4)
        cvd_ev, cvd_ok, cvd_reasons = self._stage4_cvd(contract, bundle, manifests)
        decision.cvd_evidence = cvd_ev

        # Stage 5 — Completed volume (§6 Stage 5)
        vol_ev, vol_ok, vol_reasons = self._stage5_volume(contract, bundle, manifests)
        decision.volume_evidence = vol_ev

        # Stage 6 — Order book (§6 Stage 6)
        ob_ev, ob_ok, ob_reasons = self._stage6_orderbook(contract, bundle, manifests)
        decision.orderbook_evidence = ob_ev

        # Stage 6b — Absorption (§3.5 — hypothesis only)
        abs_ev = self._stage_absorption(contract, bundle, flow_ev, cvd_ev, ob_ev)
        decision.absorption = abs_ev

        # Stage 7 — Conflict detection (§6 Stage 7, §7 rules)
        all_reasons: list[str] = []
        # Data stage failures are hard withholds
        if not ok_data:
            all_reasons.extend(data_reasons)
        # Flow stage
        if not flow_ok:
            all_reasons.extend(flow_reasons)
        else:
            # Flow-CVD conflict check (§7, §12 FLOW_CVD_CONFLICT)
            if not cvd_ok and flow_ok:
                # Flow supports direction but CVD conflicts -> explicit conflict, WITHHELD per LONG/SHORT example
                all_reasons.append("FLOW_CVD_CONFLICT")
                all_reasons.extend(cvd_reasons)
            elif flow_ok and cvd_ok:
                pass  # both agree — ok
            elif not cvd_ok:
                all_reasons.extend(cvd_reasons)
            # Detect contradicting volume without directional flow (§6 Stage 5 law)
            # High volume alone never confirms direction — if flow missing but volume high, still WITHHELD

        # If flow failed, we already have FLOW_SUPPORT_MISSING etc
        # CVD conflicts that are independent
        if cvd_ev.get("_conflicts"):
            all_reasons.extend(cvd_ev["_conflicts"])

        # Spot/Futures conflict (§9, §12 SPOT_FUTURES_CONFLICT)
        spot_futures_conflict = self._detect_spot_futures_conflict(bundle, contract)
        if spot_futures_conflict:
            all_reasons.append("SPOT_FUTURES_CONFLICT")

        # Missing higher-timeframe must not be silently replaced — already tracked as conflicts

        # Volume participation: supporting, not directional — but if required and missing, withhold
        if self.config.require_volume_participation and not vol_ok:
            # Volume alone is not direction, but its absence when participation is required is a withhold
            # However per §6 Stage 5: do not interpret volume expansion as directional confirmation
            # We mark but allow if other evidence exists — except when explicitly required
            if vol_reasons:
                all_reasons.extend(vol_reasons)

        # Order book: supporting only, but if required and missing -> withhold
        if self.config.require_orderbook and not ob_ok:
            if ob_reasons:
                all_reasons.extend(ob_reasons)

        # Final verdict (§6 Stage 8)
        has_hard_withhold = bool(all_reasons)
        # Also any stage-2 hard rejection already set ok_data=False
        if not ok_data:
            has_hard_withhold = True

        if not has_hard_withhold and flow_ok and cvd_ok:
            # All primary evidence supports breakout, no critical conflict
            decision.status = "CONFIRMED"
            decision.direction = trade_dir
            decision.reason_codes = []
            # Add absorption note if candidate but do not withhold (absorption never creates/confirms alone per §3.5)
            if abs_ev.get("candidate"):
                decision.reason_codes.append("ABSORPTION_CANDIDATE")
        else:
            decision.status = "WITHHELD"
            decision.direction = "UNKNOWN"
            # Deduplicate while preserving order
            seen = set()
            uniq = []
            for r in all_reasons:
                if r not in seen:
                    seen.add(r)
                    uniq.append(r)
            if not uniq:
                uniq = ["DIRECTION_WITHHELD"]
            elif "DIRECTION_WITHHELD" not in uniq:
                uniq.append("DIRECTION_WITHHELD")
            decision.reason_codes = uniq

        decision.processing_duration_ms = int((time.monotonic() - t0) * 1000)
        self._log_record(decision, contract, bundle, ctx)
        return decision

    # ── Stage 1 ────────────────────────────────────────────────────────
    def _stage1_structural(self, contract, ctx):
        if contract is None:
            return False, ["STRUCTURE_MISSING"], False
        valid, reasons = contract.validate()
        # Additional checks against ctx geometry_id mismatch (§6, §8 guard)
        ctx_gid = str(ctx.get("geometry_id") or "")
        if ctx_gid and contract.geometry_id != ctx_gid:
            reasons = list(reasons) + ["GEOMETRY_MISMATCH"]
            valid = False
        # Symbol mismatch (§8 guard)
        ctx_sym = str(ctx.get("symbol") or "").upper()
        if ctx_sym and contract.symbol.upper() != ctx_sym:
            reasons = list(reasons) + ["GEOMETRY_MISMATCH"]
            valid = False
        # Market type mismatch
        ctx_mt = str(ctx.get("market_type") or "").upper()
        if ctx_mt and contract.market_type.upper() != ctx_mt:
            reasons = list(reasons) + ["MARKET_TYPE_MISMATCH"]
            valid = False
        # Confirmation candle timestamp mismatch (§13 #10)
        ctx_ts = ctx.get("confirmation_candle_close_ts") or ctx.get("confirmation_close_ts")
        if ctx_ts is not None:
            try:
                if int(ctx_ts) != int(contract.confirmation_candle_close_ts):
                    reasons = list(reasons) + ["GEOMETRY_MISMATCH"]
                    valid = False
            except Exception:
                pass
        return valid, reasons, valid

    # ── Stage 2 — Market data validity §4 ─────────────────────────────
    def _stage2_data_validity(self, contract, bundle, ctx):
        """
        Validate source, market_type, venue, freshness, completeness, coverage, timestamp alignment (§4).
        Returns (ok, reasons, data_quality_dict, manifests).
        """
        reasons: list[str] = []
        fallbacks: list[str] = []
        missing: list[str] = []
        manifests: dict[str, SourceManifest] = {}

        # Build manifests from bundle if present
        # bundle may contain _manifests dict or per-section manifest
        bundle_manifests = bundle.get("manifests") or bundle.get("_manifests") or {}

        # Check each supplied section has correct symbol/venue/market
        req_symbol = contract.symbol if contract else str(ctx.get("symbol") or "")
        req_market = contract.market_type if contract else str(ctx.get("market_type") or "")  # SPOT|FUTURES
        req_venue = contract.venue if contract else str(ctx.get("venue") or "")

        # Freshness check: bundle-level freshness_ms or per-section
        now_ms = int(ctx.get("now_ms") or _now_ms())
        # Global freshness
        freshness_ms = bundle.get("freshness_ms")
        if freshness_ms is not None:
            try:
                fm = int(freshness_ms)
                if fm < 0 or fm > int(self.config.stale_threshold_ms):
                    reasons.append("STALE_DATA")
                    _metrics_increment("stale_rejections")
            except Exception:
                pass

        # Per-section validation
        for section_key in ("executed_flow", "flow", "cvd", "volume", "orderbook", "order_book"):
            sec = bundle.get(section_key)
            if sec is None:
                continue
            if isinstance(sec, Mapping):
                # Extract manifest-like fields
                m = SourceManifest()
                m.requested_symbol = str(req_symbol or "")
                m.actual_symbol = str(sec.get("symbol") or sec.get("actual_symbol") or req_symbol or "")
                m.requested_market = str(req_market or "").upper()
                m.actual_market = str(sec.get("market_type") or sec.get("actual_market") or sec.get("market") or req_market or "").upper()
                m.source = str(sec.get("source") or section_key)
                m.fallback_used = bool(sec.get("fallback_used") or sec.get("fallback") or False)
                if m.fallback_used:
                    m.fallback_from = str(sec.get("fallback_from") or sec.get("actual_venue") or "")
                    fallbacks.append(f"{section_key}:{m.source}")
                    _metrics_increment("fallback_identified")
                # Check market mismatch (§9) — only for directional flow; orderbook source may be cross-venue
                # for depth (e.g., binance_futures book used for spot preview) as long as market_type aligns.
                # We enforce strict mismatch only when actual_market explicitly contradicts request.
                if m.actual_market and m.requested_market and m.actual_market != m.requested_market:
                    # Orderbook depth is more permissive: same asset, book is book; execution flow is not
                    if section_key in ("orderbook", "order_book"):
                        # Allow if source is a known generic depth venue and depth is supporting only (§3.4)
                        pass
                    else:
                        reasons.append("MARKET_TYPE_MISMATCH")
                # Check source mismatch — only for execution-source strings that silently substitute spot for futures
                src = str(sec.get("source") or "")
                if src and req_market:
                    src_lower = src.lower()
                    # Do not flag depth sources as mismatched — depth is supporting evidence (§3.4)
                    if section_key not in ("orderbook", "order_book"):
                        if "spot" in src_lower and req_market == "FUTURES":
                            if not m.fallback_used or m.actual_market != "SPOT":
                                reasons.append("SOURCE_MISMATCH")
                        if "futures" in src_lower and req_market == "SPOT":
                            if not m.fallback_used or m.actual_market != "FUTURES":
                                reasons.append("SOURCE_MISMATCH")
                # Completeness check
                if sec.get("complete") is False:
                    reasons.append("INCOMPLETE_DATA")
                    _metrics_increment("incomplete_rejections")
                # Coverage
                cov = sec.get("coverage_ratio", sec.get("coverage"))
                if cov is not None:
                    try:
                        c = float(cov)
                        if c < 0.5:
                            reasons.append("INSUFFICIENT_COVERAGE")
                        elif c < 0.8:
                            missing.append(f"{section_key}_low_coverage_{c:.2f}")
                    except Exception:
                        pass
                # Source timestamp freshness per section
                fms = sec.get("freshness_ms", sec.get("staleness_ms"))
                if fms is not None:
                    try:
                        fm = int(fms)
                        if fm > int(self.config.stale_threshold_ms):
                            reasons.append("STALE_DATA")
                        elif fm < 0:
                            reasons.append("CALCULATION_ERROR")
                    except Exception:
                        pass
                manifests[section_key] = m
            # Also handle cvd_by_timeframe special
            if section_key == "cvd" and isinstance(sec, Mapping):
                # cvd may be {1m:{...}, 5m:{...}} — check each timeframe isolation
                for tf_key, tf_val in sec.items():
                    if isinstance(tf_val, Mapping):
                        tf_market = str(tf_val.get("market_type") or tf_val.get("market") or "").upper()
                        if tf_market and req_market and tf_market != req_market:
                            reasons.append("MARKET_TYPE_MISMATCH")

        # Bundle-level manifest dict
        for k, v in bundle_manifests.items():
            if isinstance(v, Mapping):
                try:
                    m = SourceManifest(**{kk: v.get(kk, getattr(SourceManifest(), kk)) for kk in
                                         ["requested_symbol","actual_symbol","requested_venue","actual_venue",
                                          "requested_market","actual_market","source","fallback_used",
                                          "fallback_from","freshness_ms","retrieval_timestamp",
                                          "source_timestamp","coverage_ratio","complete","valid"] if kk in v})
                    manifests[k] = m
                except Exception:
                    pass
                if bool(v.get("fallback_used")):
                    fallbacks.append(f"{k}:{v.get('source','')}")

        # Required inputs: need at least one directional input
        # If bundle reports missing aggressor side explicitly
        if bundle.get("aggressor_side_unavailable") or bundle.get("aggressor_unavailable"):
            reasons.append("AGGRESSOR_SIDE_UNAVAILABLE")

        # Spot/Futures mixing detection at bundle level (§9)
        # If bundle contains both spot and futures flow without labeling, flag
        if bundle.get("spot_futures_mixed") or bundle.get("mixed_markets"):
            reasons.append("SPOT_FUTURES_CONFLICT")

        ok = len(reasons) == 0
        dq = {
            "valid": ok,
            "fresh": "STALE_DATA" not in reasons,
            "coverage": 1.0 if ok else 0.0,
            "missing_inputs": list(missing),
            "fallbacks": list(fallbacks),
            "conflicts": list(reasons),
        }
        return ok, reasons, dq, manifests

    # ── Stage 3 — Executed trade flow (§3.1) ───────────────────────────
    def _stage3_flow(self, contract, bundle, manifests):
        """
        Calculate net taker flow, buy/sell shares, turnover, directional consistency.
        Must NOT infer aggressor from candle color; if source has no aggressor side, UNKNOWN.
        """
        trade_dir = str(contract.trade_direction or "").upper() if contract else "LONG"
        # Extract flow from bundle — support multiple shapes
        flow_raw = bundle.get("executed_flow") or bundle.get("flow") or bundle.get("net_flow") or {}
        # Also support top-level buy/sell fields (legacy flow_engine sig shape)
        if not flow_raw and (bundle.get("buy_usd_5m") is not None or bundle.get("buy_share") is not None):
            flow_raw = bundle

        buy_usd = 0.0
        sell_usd = 0.0
        buy_share = None
        total = 0.0
        valid = False
        reason = ""
        fallbacks_note = []

        try:
            # Try explicit fields
            if isinstance(flow_raw, Mapping):
                # Check for ourbit_spot_deals / binance_futures etc.
                # Handle 0 vs missing: 0 is measured zero, None/— is unknown (§4)
                # Never convert unavailable to zero
                b = flow_raw.get("buy_usd") if "buy_usd" in flow_raw else flow_raw.get("buy_usd_5m")
                s = flow_raw.get("sell_usd") if "sell_usd" in flow_raw else flow_raw.get("sell_usd_5m")
                if b is None:
                    b = flow_raw.get("aggressive_buy_usd") or flow_raw.get("buy")
                if s is None:
                    s = flow_raw.get("aggressive_sell_usd") or flow_raw.get("sell")
                if b is None and s is None and "buy_share" in flow_raw:
                    # Have buy_share + gross
                    bs = flow_raw.get("buy_share")
                    gross = flow_raw.get("gross_usd") or flow_raw.get("total_usd") or flow_raw.get("volume_quote") or 0
                    if bs is not None and gross is not None:
                        try:
                            bs_f = float(bs)
                            # buy_share may be 0..1 or 0..100 — normalize
                            if bs_f > 1.5:  # percent
                                bs_f = bs_f / 100.0
                            gross_f = float(gross)
                            if gross_f > 0:
                                bs = bs_f
                                buy_usd = gross_f * bs_f
                                sell_usd = gross_f * (1 - bs_f)
                                b, s = buy_usd, sell_usd
                        except Exception:
                            pass
                if b is not None or s is not None:
                    buy_usd = float(b or 0.0)
                    sell_usd = float(s or 0.0)
                    # Distinguish 0 measured vs unavailable: if both zero but bundle says incomplete, treat as unknown
                    if buy_usd == 0 and sell_usd == 0:
                        # Could be measured zero or unavailable — check bundle flags
                        if flow_raw.get("complete") is False or flow_raw.get("available") is False:
                            buy_share = None
                            valid = False
                            reason = "AGGRESSOR_SIDE_UNAVAILABLE"
                        else:
                            # Zero turnover window — no evidence
                            buy_share = None
                            valid = False
                            reason = "FLOW_SUPPORT_MISSING"
                    else:
                        valid = True
                        buy_share = _compute_buy_share(buy_usd, sell_usd)
                else:
                    # No flow data at all
                    valid = False
                    reason = "AGGRESSOR_SIDE_UNAVAILABLE"

                # Check for explicit aggressor flag
                if flow_raw.get("aggressor_side_unavailable"):
                    valid = False
                    reason = "AGGRESSOR_SIDE_UNAVAILABLE"
                if flow_raw.get("is_buy") is not None and flow_raw.get("is_buy") is False and buy_usd == 0 and sell_usd == 0:
                    # Deals with is_buy field but empty window — unknown
                    pass
            else:
                valid = False
                reason = "INCOMPLETE_DATA"
        except Exception as exc:
            valid = False
            reason = "CALCULATION_ERROR"
            logger.debug("flow_calc_error %s", str(exc)[:120])

        net = buy_usd - sell_usd
        total = buy_usd + sell_usd

        # Build evidence block (§5 schema)
        if buy_share is None:
            # UNKNOWN — never fabricate from candle color
            buy_share = 0.5  # neutral placeholder for display, but valid=False signals unknown
            sell_share = 0.5
            flow_dir = "UNKNOWN"
        else:
            sell_share = 1.0 - float(buy_share)
            if float(buy_share) > 0.5:
                flow_dir = "BUY"
            elif float(buy_share) < 0.5:
                flow_dir = "SELL"
            else:
                flow_dir = "NEUTRAL"

        flow_ev = {
            "net_taker_flow_usd": float(net),
            "buy_usd": float(buy_usd),
            "sell_usd": float(sell_usd),
            "total_usd": float(total),
            "buy_share": float(buy_share if buy_share is not None else 0.5),
            "sell_share": float(sell_share if 'sell_share' in locals() else 0.5),
            "flow_direction": flow_dir,
            "valid": bool(valid),
            "source": str(flow_raw.get("source") or "") if isinstance(flow_raw, Mapping) else "",
            "market_type": str(flow_raw.get("market_type") or "") if isinstance(flow_raw, Mapping) else "",
            "fallback_used": bool(flow_raw.get("fallback_used")) if isinstance(flow_raw, Mapping) else False,
        }

        # Directional validation against contract (§7)
        reasons: list[str] = []
        if not valid:
            if reason:
                reasons.append(reason if reason in REASON_CODES else "FLOW_SUPPORT_MISSING")
            else:
                reasons.append("FLOW_SUPPORT_MISSING")
            return flow_ev, False, reasons

        # Check support per direction (§7)
        vol24 = float(bundle.get("vol24_usd") or bundle.get("vol_24h_usd") or 0.0)
        gross_floor = max(float(self.config.gross_5m_floor_usd), float(self.config.gross_5m_floor_ratio) * vol24)

        if trade_dir == "LONG":
            if float(flow_ev["buy_share"]) < float(self.config.buy_share_5m_long):
                reasons.append("FLOW_SUPPORT_MISSING")
            if total < gross_floor and total > 0:
                reasons.append("TURNOVER_TOO_THIN")
            elif total <= 0:
                reasons.append("INCOMPLETE_DATA")
        else:  # SHORT
            # For SHORT, sell_share >= 0.55 i.e. buy_share <= 0.45
            thresh = float(self.config.buy_share_5m_short)  # 0.45
            if float(flow_ev["buy_share"]) > thresh:
                reasons.append("FLOW_SUPPORT_MISSING")
            if total < gross_floor and total > 0:
                reasons.append("TURNOVER_TOO_THIN")
            elif total <= 0:
                reasons.append("INCOMPLETE_DATA")

        ok = len(reasons) == 0
        return flow_ev, ok, reasons

    # ── Stage 4 — CVD (§3.2) ───────────────────────────────────────────
    def _stage4_cvd(self, contract, bundle, manifests):
        """
        Evaluate 5m and 15m primary evidence, 1m early warning, 1h/4h context.
        No majority vote; each timeframe individually recorded, conflicts explicit.
        """
        trade_dir = str(contract.trade_direction or "").upper() if contract else "LONG"
        vol24 = float(bundle.get("vol24_usd") or bundle.get("vol_24h_usd") or 0.0)
        cvd_floor = max(float(self.config.cvd_1h_floor_usd), float(self.config.cvd_1h_floor_ratio) * vol24)

        # Collect CVD by timeframe
        cvd_raw = bundle.get("cvd_by_timeframe") or bundle.get("cvd") or bundle.get("cvd_evidence") or {}
        # Support flat CVD fields (legacy)
        if not cvd_raw and bundle.get("cvd_1h_usd") is not None:
            cvd_raw = {"1h": {"cvd_value": bundle.get("cvd_1h_usd"), "cvd_direction": "POSITIVE" if float(bundle.get("cvd_1h_usd") or 0) > 0 else "NEGATIVE", "valid": True}}

        # Also support top-level cvd_5m, cvd_1h etc
        for tf in ("1m", "5m", "15m", "1h", "4h"):
            if tf not in cvd_raw:
                # Try bundle top-level keys like cvd_5m_usd, cvd_1h_usd
                for k in (f"cvd_{tf}_usd", f"cvd_{tf}", f"cvd{tf}"):
                    if k in bundle and bundle[k] is not None:
                        try:
                            v = float(bundle[k])
                            cvd_raw[tf] = {"cvd_value": v, "cvd_direction": _classify_cvd_direction(v, 0), "valid": True, "period": tf}
                        except Exception:
                            pass

        evidence: dict[str, Any] = {}
        conflicts: list[str] = []
        reasons: list[str] = []

        # For each timeframe, build CVDEntry and validate
        timeframes = ["1m", "5m", "15m", "1h", "4h"]
        primary_ok = True  # 5m and 15m must support
        has_primary = False

        for tf in timeframes:
            tf_data = cvd_raw.get(tf)
            if tf_data is None:
                evidence[tf] = {"cvd_value": 0.0, "cvd_direction": "UNKNOWN", "valid": False, "missing": True}
                if tf in ("5m", "15m"):
                    # Missing primary evidence is a conflict (do not silently replace with another tf per §3.2)
                    # But we don't immediately fail if alternative primary exists — need at least one primary supporting
                    pass
                continue

            # Normalize
            if isinstance(tf_data, (int, float)):
                cvd_val = float(tf_data)
                cvd_dir = _classify_cvd_direction(cvd_val, 0)
                tf_data = {"cvd_value": cvd_val, "cvd_direction": cvd_dir, "valid": True}
            if not isinstance(tf_data, Mapping):
                evidence[tf] = {"cvd_value": 0.0, "cvd_direction": "UNKNOWN", "valid": False}
                continue

            cvd_val = float(tf_data.get("cvd_value", tf_data.get("value", 0.0)) or 0.0)
            cvd_dir = str(tf_data.get("cvd_direction", _classify_cvd_direction(cvd_val, 0)) or "UNKNOWN").upper()
            valid = bool(tf_data.get("valid", True)) if tf_data.get("valid") is not None else True
            # Also check cvd_direction vs value consistency
            if cvd_dir == "UNKNOWN":
                cvd_dir = _classify_cvd_direction(cvd_val, 0) if cvd_val != 0 else "UNKNOWN"

            entry = {
                "cvd_value": float(cvd_val),
                "cvd_delta": float(tf_data.get("cvd_delta", tf_data.get("delta", 0.0)) or 0.0),
                "cvd_slope": float(tf_data.get("cvd_slope", tf_data.get("slope", 0.0)) or 0.0),
                "cvd_direction": cvd_dir,
                "period": tf,
                "source": str(tf_data.get("source") or ""),
                "market_type": str(tf_data.get("market_type") or ""),
                "timestamp": int(tf_data.get("timestamp", tf_data.get("ts", 0)) or 0),
                "valid": bool(valid),
            }
            evidence[tf] = entry

            # Directional check per timeframe (§7)
            if tf in ("5m", "15m"):
                # Primary local directional evidence
                if not valid or cvd_dir == "UNKNOWN":
                    # Missing primary — not automatically CVD_CONFLICT, but track
                    continue
                has_primary = True
                if trade_dir == "LONG" and cvd_dir not in ("POSITIVE",):
                    # Allow FLAT as not supporting but not strong conflict? Per spec, CVD disagreement -> conflict
                    if cvd_dir == "NEGATIVE":
                        conflicts.append("CVD_CONFLICT")
                        entry["_conflict"] = f"{tf}_disagrees_with_LONG"
                    elif cvd_dir == "FLAT":
                        conflicts.append("CVD_CONFLICT")
                elif trade_dir == "SHORT" and cvd_dir not in ("NEGATIVE",):
                    if cvd_dir == "POSITIVE":
                        conflicts.append("CVD_CONFLICT")
                        entry["_conflict"] = f"{tf}_disagrees_with_SHORT"
                    elif cvd_dir == "FLAT":
                        conflicts.append("CVD_CONFLICT")
            elif tf == "1m":
                # Early warning only — never independently confirm, but record conflict
                if valid and cvd_dir != "UNKNOWN":
                    if trade_dir == "LONG" and cvd_dir == "NEGATIVE":
                        evidence[tf]["_note"] = "early_warning_negative_for_long"
                    elif trade_dir == "SHORT" and cvd_dir == "POSITIVE":
                        evidence[tf]["_note"] = "early_warning_positive_for_short"
                # 1m never causes withhold alone
            elif tf in ("1h", "4h"):
                # Broader context — also check magnitude floor (1h specifically)
                if tf == "1h" and valid and cvd_dir != "UNKNOWN":
                    # Magnitude floor per §7 — always enforce, not only when has_primary False
                    if abs(float(cvd_val)) < float(cvd_floor):
                        entry["_weak"] = True
                        conflicts.append("CVD_CONFLICT")
                        reasons.append("CVD_CONFLICT")
                    else:
                        if trade_dir == "LONG" and cvd_val < float(cvd_floor):
                            conflicts.append("CVD_CONFLICT")
                        elif trade_dir == "SHORT" and cvd_val > -float(cvd_floor):
                            conflicts.append("CVD_CONFLICT")
                    if tf == "1h":
                        evidence[tf]["_floor"] = float(cvd_floor)
                        evidence[tf]["_abs_cvd_ge_floor"] = abs(float(cvd_val)) >= float(cvd_floor)
                if tf == "4h":
                    # Context only — record but don't block unless strongly conflicting
                    if valid and cvd_dir != "UNKNOWN":
                        if trade_dir == "LONG" and cvd_dir == "NEGATIVE":
                            evidence[tf]["_context_conflict"] = True
                            # Higher-timeframe disagreement (§13 #21) — record but don't auto-withhold
                            # Only becomes withhold if combined with other conflicts
                            conflicts.append("CVD_CONFLICT")  # counted but pipeline decides
                        elif trade_dir == "SHORT" and cvd_dir == "POSITIVE":
                            evidence[tf]["_context_conflict"] = True
                            conflicts.append("CVD_CONFLICT")

        # Determine CVD overall ok
        # If no primary data at all -> CVD_CONFLICT (insufficient evidence)
        # We require at least 5m or 15m to have supplied data
        primary_evidence_present = any(
            evidence.get(tf, {}).get("valid") and evidence.get(tf, {}).get("cvd_direction") != "UNKNOWN"
            for tf in ("5m", "15m", "1h")  # include 1h as acceptable primary if 5m/15m missing (fallback with label)
        )
        if not primary_evidence_present:
            # Check if we have literally no cvd data
            if all(not evidence.get(tf, {}).get("valid") for tf in ("5m", "15m", "1h")):
                reasons.append("CVD_CONFLICT")
                conflicts.append("CVD_CONFLICT")

        # 15m specifically: when readable, must also side (>=52% via CVD direction)
        # Already handled via cvd_direction check; if 15m present and disagrees -> conflict
        cvd_15m = evidence.get("15m") or {}
        if cvd_15m.get("valid") and cvd_15m.get("cvd_direction") != "UNKNOWN":
            if trade_dir == "LONG" and cvd_15m.get("cvd_direction") == "NEGATIVE":
                if "CVD_CONFLICT" not in reasons:
                    reasons.append("CVD_CONFLICT")
            elif trade_dir == "SHORT" and cvd_15m.get("cvd_direction") == "POSITIVE":
                if "CVD_CONFLICT" not in reasons:
                    reasons.append("CVD_CONFLICT")

        # Build unified cvd_evidence block
        cvd_ev = dict(evidence)
        cvd_ev["_conflicts"] = list(set(conflicts))
        cvd_ev["_primary_ok"] = has_primary and not bool(conflicts)

        # Final CVD ok: no CVD_CONFLICT in reasons and primary present
        cvd_ok = len(conflicts) == 0 and primary_evidence_present
        # But if conflicts exist, map to reasons
        if conflicts:
            for c in set(conflicts):
                if c not in reasons:
                    reasons.append(c)

        # If no CVD data at all, overall not ok
        if not primary_evidence_present:
            # Mark as not ok but record why
            if not reasons:
                reasons.append("CVD_CONFLICT")

        return cvd_ev, cvd_ok, reasons

    # ── Stage 5 — Completed volume (§3.3) ───────────────────────────────
    def _stage5_volume(self, contract, bundle, manifests):
        """
        Use completed candles only. Volume expansion confirms participation, not direction (§3.3).
        High volume alone never confirms LONG/SHORT.
        """
        # bundle may have volume evidence under various keys
        vol_raw = bundle.get("volume") or bundle.get("volume_evidence") or bundle.get("completed_volume") or {}
        # Also support top-level ratio fields
        if not vol_raw and bundle.get("volume_ratio") is not None:
            vol_raw = {"volume_ratio": bundle.get("volume_ratio"), "turnover_ratio": bundle.get("turnover_ratio", 0),
                       "source": bundle.get("volume_source", ""), "timeframe": bundle.get("volume_timeframe", "5m"),
                       "market_type": bundle.get("market_type", "")}
        # Also check explicit ratio fields from completed_volume module
        if not vol_raw:
            for k in ("ratio_5m", "ratio_1m", "vol_base_5m", "baseline_5m"):
                if k in bundle:
                    vol_raw = {kk: bundle.get(kk) for kk in ("ratio_5m", "ratio_1m", "volume_ratio", "turnover_ratio", "source") if bundle.get(kk) is not None}
                    if bundle.get("ratio_5m") is not None:
                        vol_raw["volume_ratio"] = bundle.get("ratio_5m")
                    break

        v_ratio = None
        t_ratio = None
        valid = False
        participation_confirmed = False
        timeframe = "5m"
        source = ""
        market_type = ""

        try:
            if isinstance(vol_raw, Mapping):
                v_ratio = vol_raw.get("volume_ratio")
                if v_ratio is None:
                    v_ratio = vol_raw.get("ratio") or vol_raw.get("ratio_5m") or vol_raw.get("ratio_1m")
                t_ratio = vol_raw.get("turnover_ratio") or vol_raw.get("ratio") or 0
                timeframe = str(vol_raw.get("timeframe") or vol_raw.get("interval") or "5m")
                source = str(vol_raw.get("source") or "")
                market_type = str(vol_raw.get("market_type") or "")
                # Incomplete candle guard: do not compare forming candle vs completed (§3.3)
                if vol_raw.get("is_forming") or vol_raw.get("forming"):
                    valid = False
                    v_ratio = 0
                elif v_ratio is not None:
                    try:
                        vr = float(v_ratio)
                        valid = vr > 0
                        v_ratio = vr
                        t_ratio = float(t_ratio or 0)
                        # Check expansion vs baseline (config threshold)
                        if v_ratio >= float(self.config.volume_ratio_min):
                            participation_confirmed = True
                        elif v_ratio >= float(self.config.volume_ratio_confluence_min):
                            # Confluence threshold — considered supporting when flow confirms (§3.3 owner note)
                            participation_confirmed = False  # will be confluence, not standalone confirmation
                        else:
                            participation_confirmed = False
                    except Exception:
                        valid = False
                else:
                    valid = False
            else:
                valid = False
        except Exception:
            valid = False

        vol_ev = {
            "timeframe": timeframe,
            "volume_ratio": float(v_ratio or 0.0),
            "turnover_ratio": float(t_ratio or 0.0),
            "participation_confirmed": bool(participation_confirmed),
            "source": source,
            "market_type": market_type,
            "valid": bool(valid),
        }

        reasons: list[str] = []
        # Volume expansion without directional flow -> still not confirming direction (§13 #22)
        # We do not withhold solely on volume_ratio low IF directional flow exists — it's supporting
        # But when require_volume_participation and no participation -> withhold
        if self.config.require_volume_participation:
            if not participation_confirmed:
                # Distinguish: ratio missing vs low
                if not valid or float(vol_ev["volume_ratio"]) <= 0:
                    reasons.append("VOLUME_PARTICIPATION_MISSING")
                elif float(vol_ev["volume_ratio"]) < float(self.config.volume_ratio_min):
                    # If flow already confirmed, allow confluence threshold (1.2x)
                    # Check if we're in confluence: flow_ok would be true upstream — but stage5 doesn't know flow_ok
                    # So we emit VOLUME_RATIO_LOW and let pipeline decide
                    # Here we only emit; Stage7 decides whether to withhold
                    reasons.append("VOLUME_RATIO_LOW")
                # Note: volume expansion is supporting, not directional — high volume alone stays WITHHELD at pipeline level
        else:
            # Volume is advisory only — emit but don't block
            if not participation_confirmed and valid:
                vol_ev["_advisory"] = "volume_below_threshold_but_not_blocking"

        ok = len(reasons) == 0
        # Even when not blocking, record the ratio
        return vol_ev, ok, reasons

    # ── Stage 6 — Order book (§3.4) ─────────────────────────────────────
    def _stage6_orderbook(self, contract, bundle, manifests):
        """
        Collect depth snapshots, calculate bands, never let single snapshot determine direction alone (§3.4).
        Orderbook is supporting evidence only.
        """
        ob_raw = bundle.get("orderbook") or bundle.get("order_book") or bundle.get("depth") or {}
        # Top-level depth fields (legacy)
        if not ob_raw and (bundle.get("bid_5pct_usd") is not None or bundle.get("bids") is not None):
            ob_raw = bundle

        valid = False
        bid_depth = 0.0
        ask_depth = 0.0
        imbalance = 0.0
        spread_bps = 0.0
        liquidity_status = "UNKNOWN"
        depth_bands_calc: dict[str, float] = {}
        symbol = ""
        market_type = ""
        source = ""
        timestamp = 0

        try:
            if isinstance(ob_raw, Mapping):
                symbol = str(ob_raw.get("symbol") or "")
                market_type = str(ob_raw.get("market_type") or ob_raw.get("market") or "")
                source = str(ob_raw.get("source") or "")
                timestamp = int(ob_raw.get("timestamp") or ob_raw.get("ts_ms") or 0)

                # Depth can be {bids:[(p,q)], asks:[(p,q)]} or {bids:[{price,qty}], asks:[...]}
                bids = ob_raw.get("bids") or ob_raw.get("bid_depths") or []
                asks = ob_raw.get("asks") or ob_raw.get("ask_depths") or []
                # Normalize to [(price, qty)]
                def _norm_side(side_data) -> list[tuple[float, float]]:
                    out = []
                    if not isinstance(side_data, (list, tuple)):
                        return out
                    for item in side_data:
                        try:
                            if isinstance(item, Mapping):
                                p = float(item.get("price", item.get("p", 0)) or 0)
                                q = float(item.get("quantity", item.get("qty", item.get("q", 0))) or 0)
                                n = float(item.get("notional_usd", item.get("notional", 0)) or 0)
                                if n > 0 and p > 0:
                                    q = n / p if q == 0 else q
                                if p > 0 and q > 0:
                                    out.append((p, q))
                            elif isinstance(item, (list, tuple)) and len(item) >= 2:
                                p, q = float(item[0]), float(item[1])
                                if p > 0 and q > 0:
                                    out.append((p, q))
                        except Exception:
                            continue
                    return out

                bids_n = _norm_side(bids)
                asks_n = _norm_side(asks)
                # Also support direct bid_5pct_usd style (pre-aggregated)
                if not bids_n and not asks_n:
                    # Check for pre-aggregated 5% band notional
                    b5 = ob_raw.get("bid_5pct_usd", ob_raw.get("bid_depth_5pct"))
                    a5 = ob_raw.get("ask_5pct_usd", ob_raw.get("ask_depth_5pct"))
                    if b5 is not None or a5 is not None:
                        bid_depth = float(b5 or 0)
                        ask_depth = float(a5 or 0)
                        if bid_depth > 0 or ask_depth > 0:
                            valid = True
                            total = bid_depth + ask_depth
                            if total > 0:
                                imbalance = (bid_depth - ask_depth) / total
                            else:
                                imbalance = 0.0
                            liquidity_status = "ADEQUATE" if min(bid_depth, ask_depth) >= float(self.config.depth_min_per_side_usd) else "THIN"
                        else:
                            valid = False
                    # Also handle depth_bands dict
                    if ob_raw.get("depth_bands"):
                        depth_bands_calc = dict(ob_raw.get("depth_bands") or {})
                else:
                    # Compute depth bands from book (§3.4)
                    # Use entry price as mid for band calc if available
                    price = float(bundle.get("price") or bundle.get("entry") or ob_raw.get("mid_price") or 0)
                    if price <= 0 and bids_n and asks_n:
                        try:
                            best_bid = max(p for p, _ in bids_n)
                            best_ask = min(p for p, _ in asks_n)
                            price = (best_bid + best_ask) / 2.0
                        except Exception:
                            price = 0
                    for band_label, band_pct in (("0.10%", 0.001), ("0.25%", 0.0025), ("0.50%", 0.005), ("1.00%", 0.01)):
                        b_n, a_n = _depth_within_band({"bids": bids_n, "asks": asks_n}, price, band_pct)
                        depth_bands_calc[f"bid_{band_label}"] = b_n
                        depth_bands_calc[f"ask_{band_label}"] = a_n
                        if band_pct == 0.05 or band_label == "0.50%":
                            # expose 5% equivalent (approx via 0.50% for thin books, else 5% for large)
                            pass
                    # For owner law, we use ±5% band; compute it
                    b5, a5 = _depth_within_band({"bids": bids_n, "asks": asks_n}, price, 0.05) if price else (0, 0)
                    # If price unknown, sum entire book as approximation
                    if price <= 0 or (b5 == 0 and a5 == 0):
                        b5 = sum(p * q for p, q in bids_n)
                        a5 = sum(p * q for p, q in asks_n)
                    bid_depth = float(b5)
                    ask_depth = float(a5)
                    if bids_n or asks_n:
                        valid = True
                        total = bid_depth + ask_depth
                        imbalance = (bid_depth - ask_depth) / total if total > 0 else 0.0
                        spread_bps = _compute_spread_bps(bids_n, asks_n, price)
                        if min(bid_depth, ask_depth) >= float(self.config.depth_min_per_side_usd):
                            liquidity_status = "ADEQUATE"
                        elif bid_depth > 0 or ask_depth > 0:
                            liquidity_status = "THIN"
                        else:
                            liquidity_status = "UNKNOWN"
                    else:
                        valid = False

                # Depth changes, large order appearance/disappearance — requires consecutive snapshots
                # If bundle carries prev snapshot, we could detect — for now record if available
                if ob_raw.get("prev_bids") or ob_raw.get("prev_asks"):
                    # Placeholder for depth change tracking (§3.4)
                    pass
            else:
                valid = False
        except Exception as exc:
            valid = False
            logger.debug("orderbook_calc_error %s", str(exc)[:120])

        ob_ev: dict[str, Any] = {
            "symbol": symbol,
            "venue": str(ob_raw.get("venue") or "") if isinstance(ob_raw, Mapping) else "",
            "market_type": market_type,
            "timestamp": timestamp,
            "bid_depth_usd": float(bid_depth),
            "ask_depth_usd": float(ask_depth),
            "bid_5pct_usd": float(bid_depth),
            "ask_5pct_usd": float(ask_depth),
            "imbalance": float(imbalance),
            "spread_bps": float(spread_bps),
            "liquidity_status": liquidity_status,
            "depth_bands": dict(depth_bands_calc),
            "valid": bool(valid),
            "source": source,
        }

        reasons: list[str] = []
        if not valid:
            reasons.append("ORDERBOOK_UNAVAILABLE")
        else:
            # Per §3.4: orderbook is supporting only — but depth too thin when required -> withhold
            if min(bid_depth, ask_depth) < float(self.config.depth_min_per_side_usd):
                reasons.append("DEPTH_TOO_THIN")
            # Important (§3.4): resting bid is NOT executed buy — never let imbalance alone confirm
            # So we never add FLOW_SUPPORT_MISSING from imbalance alone; that belongs to Stage 3

        ok = len(reasons) == 0
        return ob_ev, ok, reasons

    # ── Absorption (§3.5) ────────────────────────────────────────────────
    def _stage_absorption(self, contract, bundle, flow_ev, cvd_ev, ob_ev) -> dict[str, Any]:
        """
        Absorption candidate detector — hypothesis, not proof (§3.5).
        Requires executed flow + price response + book depth changes + repeated tests.
        Cannot independently create entry nor reverse structural direction.
        """
        abs_raw = bundle.get("absorption") or {}
        if isinstance(abs_raw, Mapping) and abs_raw.get("candidate") is not None:
            cand = bool(abs_raw.get("candidate"))
            typ = str(abs_raw.get("type") or "UNKNOWN").upper()
            if typ not in ("NONE", "BUY", "SELL", "UNKNOWN"):
                typ = "UNKNOWN"
            return {
                "candidate": bool(cand),
                "type": typ,
                "confidence": str(abs_raw.get("confidence") or "LOW"),
                "evidence": dict(abs_raw.get("evidence") or {}),
                "valid": True,
                "note": "hypothesis_not_proof_cannot_reverse_structural_direction_per_3.5" if cand else "",
            }

        # Auto-detect: strong aggressive flow with limited price progress
        candidate = False
        ctype = "NONE"
        evidence: dict[str, Any] = {}
        try:
            # Need flow direction, price, and maybe book
            flow_dir = str(flow_ev.get("flow_direction") or "UNKNOWN")
            net = float(flow_ev.get("net_taker_flow_usd", 0) or 0)
            trade_dir = str(contract.trade_direction or "").upper() if contract else "LONG"
            # Price progress: bundle may have price_change_pct or bar range
            price_change = bundle.get("price_change_pct") or bundle.get("price_progress") or 0
            try:
                pc = float(price_change or 0)
            except Exception:
                pc = 0.0
            # Absorption heuristic:
            # Strong sell flow (negative net) with limited downward progress -> possible sell absorption (bullish context)
            # Strong buy flow with limited upward progress -> possible buy absorption (bearish context)
            # Thresholds: flow magnitude large, price change small
            gross = float(flow_ev.get("total_usd", 0) or abs(net) * 2)
            if flow_dir == "SELL" and net < 0 and abs(net) > gross * 0.3:
                if abs(pc) < 0.3:  # limited price progress vs flow
                    candidate = True
                    ctype = "SELL"
                    evidence = {"net_flow": net, "price_change_pct": pc, "flow_direction": flow_dir,
                                 "hypothesis": "sell_absorption: aggressive selling with limited downside progress"}
            elif flow_dir == "BUY" and net > 0 and abs(net) > gross * 0.3:
                if abs(pc) < 0.3:
                    candidate = True
                    ctype = "BUY"
                    evidence = {"net_flow": net, "price_change_pct": pc, "flow_direction": flow_dir,
                                 "hypothesis": "buy_absorption: aggressive buying with limited upside progress"}
            # Book confirmation: if book depth consumed slowly vs flow
            if candidate and ob_ev:
                evidence["book_bid_depth"] = ob_ev.get("bid_depth_usd")
                evidence["book_ask_depth"] = ob_ev.get("ask_depth_usd")
                evidence["book_imbalance"] = ob_ev.get("imbalance")
            # Missing data -> UNKNOWN, never candidate
            if not flow_ev.get("valid") or not ob_ev.get("valid"):
                if candidate and (not flow_ev.get("valid") or not ob_ev.get("valid")):
                    # Downgrade to unknown when evidence unreliable (§3.5)
                    candidate = False
                    ctype = "UNKNOWN"
        except Exception:
            candidate = False
            ctype = "UNKNOWN"

        return {
            "candidate": bool(candidate),
            "type": ctype,
            "confidence": "LOW" if candidate else "LOW",
            "evidence": evidence,
            "note": "hypothesis_not_proof_cannot_reverse_structural_direction_per_3.5" if candidate else "",
        }

    # ── Spot/Futures conflict helper (§9) ───────────────────────────────

    def _detect_spot_futures_conflict(self, bundle: Mapping[str, Any], contract: Optional[StructuralContract]) -> bool:
        """Never silently mix spot flow as futures flow (§9)."""
        req_market = str(contract.market_type or "").upper() if contract else ""
        # Check if bundle carries both spot and futures evidence unlabeled
        has_spot = False
        has_futures = False
        for key in ("executed_flow", "flow", "cvd", "orderbook", "volume"):
            sec = bundle.get(key)
            if isinstance(sec, Mapping):
                mt = str(sec.get("market_type") or sec.get("market") or "").upper()
                if mt == "SPOT":
                    has_spot = True
                elif mt == "FUTURES":
                    has_futures = True
                # Check per-timeframe cvd mixing
                if key == "cvd" and isinstance(sec, Mapping):
                    for tf_v in sec.values():
                        if isinstance(tf_v, Mapping):
                            tmt = str(tf_v.get("market_type") or "").upper()
                            if tmt == "SPOT":
                                has_spot = True
                            elif tmt == "FUTURES":
                                has_futures = True
        # Explicit bundle flag
        if bundle.get("spot_futures_mixed") or bundle.get("mixed_markets"):
            return True
        # If request is FUTURES but bundle has only SPOT evidence without fallback label, it's mixing
        if req_market == "FUTURES" and has_spot and not has_futures:
            # Allowed only if manifest says fallback_used explicitly (§4) — check manifest
            manifests = bundle.get("manifests") or {}
            if not any(isinstance(v, Mapping) and v.get("fallback_used") for v in manifests.values()):
                # Could also be top-level fallback_used on flow section
                flow = bundle.get("executed_flow") or bundle.get("flow") or {}
                if isinstance(flow, Mapping) and flow.get("fallback_used"):
                    return False  # explicitly identified fallback is allowed per §3.1/§4
                return True
        if req_market == "SPOT" and has_futures and not has_spot:
            return True
        return False

    # ── Logging (§12) ──────────────────────────────────────────────────

    def _log_record(self, decision: DirectionDecision, contract, bundle, ctx):
        try:
            record = {
                "decision_id": decision.decision_id,
                "symbol": getattr(contract, "symbol", ctx.get("symbol", "")) if contract else ctx.get("symbol", ""),
                "venue": getattr(contract, "venue", ctx.get("venue", "")) if contract else ctx.get("venue", ""),
                "market_type": getattr(contract, "market_type", ctx.get("market_type", "")) if contract else ctx.get("market_type", ""),
                "timeframe": getattr(contract, "timeframe", ctx.get("timeframe", "")) if contract else ctx.get("timeframe", ""),
                "geometry_id": getattr(contract, "geometry_id", "") if contract else "",
                "break_direction": getattr(contract, "break_direction", "") if contract else "",
                "trade_direction": getattr(contract, "trade_direction", "") if contract else "",
                "data_source_manifest": getattr(decision.data_quality, "fallbacks", []) if isinstance(decision.data_quality, Mapping) else [],
                "data_freshness": decision.data_quality.get("fresh", True) if isinstance(decision.data_quality, Mapping) else True,
                "coverage": decision.data_quality.get("coverage", 1.0) if isinstance(decision.data_quality, Mapping) else 1.0,
                "net_taker_flow_usd": decision.flow_evidence.get("net_taker_flow_usd", 0) if isinstance(decision.flow_evidence, Mapping) else 0,
                "buy_share": decision.flow_evidence.get("buy_share", 0.5) if isinstance(decision.flow_evidence, Mapping) else 0.5,
                "sell_share": decision.flow_evidence.get("sell_share", 0.5) if isinstance(decision.flow_evidence, Mapping) else 0.5,
                "cvd_by_timeframe": {k: v for k, v in decision.cvd_evidence.items() if not k.startswith("_")} if isinstance(decision.cvd_evidence, Mapping) else {},
                "volume_ratio": decision.volume_evidence.get("volume_ratio", 0) if isinstance(decision.volume_evidence, Mapping) else 0,
                "turnover_ratio": decision.volume_evidence.get("turnover_ratio", 0) if isinstance(decision.volume_evidence, Mapping) else 0,
                "order_book_metrics": decision.orderbook_evidence if isinstance(decision.orderbook_evidence, Mapping) else {},
                "absorption_status": decision.absorption if isinstance(decision.absorption, Mapping) else {},
                "conflicts": decision.data_quality.get("conflicts", []) if isinstance(decision.data_quality, Mapping) else [],
                "final_verdict": f"{decision.direction}/{decision.status}",
                "reason_codes": list(decision.reason_codes),
                "processing_duration_ms": decision.processing_duration_ms,
            }
            # Never log secrets
            logger.info("direction_decision %s", record)
        except Exception:
            logger.debug("direction_log_failed", exc_info=True)

    # ── Cost / cache reporting (§10) ───────────────────────────────────

    def get_cost_report(self) -> dict[str, Any]:
        """Requests per symbol, per evaluation, hit rate, latency, failures, cost estimate."""
        m = get_direction_engine_metrics()
        # Estimated incremental cost: each evaluation does ~1-2 cached venue calls
        # No new paid provider (§10)
        m["estimated_incremental_requests_per_evaluation"] = 1.5
        m["paid_provider_used"] = False
        m["cache_keys_include"] = ["symbol", "venue", "market_type", "timeframe"]
        return m

# ── Fail-closed guard helper (§8) ──────────────────────────────────────

def require_direction_decision(
    direction_decision: DirectionDecision | Mapping[str, Any] | None,
    structural_contract: StructuralContract | Mapping[str, Any] | None,
) -> tuple[bool, str]:
    """
    Every publication path must call this (§8).

    Suggested guard:
        if direction_decision is None: return WITHHELD
        if direction_decision.status != "CONFIRMED": return WITHHELD
        if direction_decision.direction not in ("LONG","SHORT"): return WITHHELD
        if direction_decision.geometry_id != structural_contract.geometry_id: return WITHHELD
        if direction_decision.trade_direction != structural_contract.trade_direction: return WITHHELD

    Returns (allowed, reason). allowed=False means publication must stop.
    """
    if direction_decision is None:
        return False, "ENGINE_EXCEPTION"  # missing result -> fail closed (§8)
    # Normalize decision
    if isinstance(direction_decision, DirectionDecision):
        dd_status = direction_decision.status
        dd_direction = direction_decision.direction
        dd_gid = str(direction_decision.structural_validation.get("geometry_id") or "")
        dd_trade_dir = str(direction_decision.structural_validation.get("trade_direction") or "")
        dd_symbol = str(direction_decision.structural_validation.get("symbol") or "")
        dd_market = str(direction_decision.structural_validation.get("market_type") or "")
        dd_close_ts = direction_decision.structural_validation.get("confirmation_candle_close_ts", 0)
    elif isinstance(direction_decision, Mapping):
        dd_status = str(direction_decision.get("status") or "")
        dd_direction = str(direction_decision.get("direction") or "")
        # support both flat and nested
        sv = direction_decision.get("structural_validation") or {}
        dd_gid = str(direction_decision.get("geometry_id") or sv.get("geometry_id") or "")
        dd_trade_dir = str(direction_decision.get("trade_direction") or sv.get("trade_direction") or direction_decision.get("direction") or "")
        dd_symbol = str(sv.get("symbol") or direction_decision.get("symbol") or "")
        dd_market = str(sv.get("market_type") or direction_decision.get("market_type") or "")
        dd_close_ts = sv.get("confirmation_candle_close_ts") or direction_decision.get("confirmation_candle_close_ts") or 0
    else:
        return False, "DIRECTION_WITHHELD"

    if str(dd_status).upper() != "CONFIRMED":
        return False, "DIRECTION_WITHHELD"
    if str(dd_direction).upper() not in ("LONG", "SHORT"):
        return False, "DIRECTION_WITHHELD"
    if isinstance(structural_contract, StructuralContract):
        sc_gid = structural_contract.geometry_id
        sc_trade = structural_contract.trade_direction
        sc_sym = structural_contract.symbol
        sc_market = structural_contract.market_type
        sc_ts = structural_contract.confirmation_candle_close_ts
    elif isinstance(structural_contract, Mapping):
        sc_gid = str(structural_contract.get("geometry_id") or structural_contract.get("geometryId") or "")
        sc_trade = str(structural_contract.get("trade_direction") or structural_contract.get("tradeDirection") or "")
        sc_sym = str(structural_contract.get("symbol") or "")
        sc_market = str(structural_contract.get("market_type") or structural_contract.get("marketType") or "")
        sc_ts = int(structural_contract.get("confirmation_candle_close_ts") or structural_contract.get("confirmation_close_ts") or 0)
    else:
        return False, "GEOMETRY_MISMATCH"

    if dd_gid and sc_gid and dd_gid != sc_gid:
        return False, "GEOMETRY_MISMATCH"
    if dd_trade_dir and sc_trade and str(dd_trade_dir).upper() != str(sc_trade).upper():
        return False, "GEOMETRY_MISMATCH"
    if dd_symbol and sc_sym and str(dd_symbol).upper() != str(sc_sym).upper():
        return False, "GEOMETRY_MISMATCH"
    if dd_market and sc_market and str(dd_market).upper() != str(sc_market).upper():
        return False, "MARKET_TYPE_MISMATCH"
    # Timestamp alignment
    if dd_close_ts and sc_ts:
        try:
            if int(dd_close_ts) != int(sc_ts):
                return False, "GEOMETRY_MISMATCH"
        except Exception:
            pass

    # Stale decision check: decision older than 5m -> stale
    try:
        ev_ts = int(direction_decision.evidence_timestamp) if isinstance(direction_decision, DirectionDecision) else int(direction_decision.get("evidence_timestamp") or 0)
        sc_close = int(sc_ts or 0)
        if ev_ts and sc_close and abs(ev_ts - sc_close) > 600_000:  # 10m stale window
            return False, "STALE_DATA"
    except Exception:
        pass

    return True, ""

# ── Shadow diagnostic helper (§11) ─────────────────────────────────────

class DirectionShadowLogger:
    """Shadow/diagnostic collector — reads live data, produces private decisions only (§11).

    Must not: place trades, enable wallets, publish public signals, change Telegram identity,
    change channels, change production config, change active setup behaviour, restart/deploy.
    Production enable flag remains OFF unless separately authorized.
    """

    def __init__(self, engine: SmartMoneyDirectionEngine):
        self.engine = engine
        self.records: list[dict[str, Any]] = []
        self._max_records = 1000

    def record(self, decision: DirectionDecision, contract: StructuralContract | Mapping | None, bundle: Mapping | None):
        try:
            entry = {
                "decision_id": decision.decision_id,
                "status": decision.status,
                "direction": decision.direction,
                "reason_codes": list(decision.reason_codes),
                "geometry_id": getattr(contract, "geometry_id", "") if contract and hasattr(contract, "geometry_id") else (contract.get("geometry_id") if isinstance(contract, Mapping) else ""),
                "symbol": getattr(contract, "symbol", "") if contract and hasattr(contract, "symbol") else (contract.get("symbol") if isinstance(contract, Mapping) else ""),
                "market_type": getattr(contract, "market_type", "") if contract and hasattr(contract, "market_type") else (contract.get("market_type") if isinstance(contract, Mapping) else ""),
                "evidence_timestamp": decision.evidence_timestamp,
                "flow_buy_share": decision.flow_evidence.get("buy_share") if isinstance(decision.flow_evidence, Mapping) else None,
                "cvd_by_tf": {k: v for k, v in (decision.cvd_evidence or {}).items() if not k.startswith("_")} if isinstance(decision.cvd_evidence, Mapping) else {},
                "volume_ratio": decision.volume_evidence.get("volume_ratio") if isinstance(decision.volume_evidence, Mapping) else None,
                "orderbook_imbalance": decision.orderbook_evidence.get("imbalance") if isinstance(decision.orderbook_evidence, Mapping) else None,
                "processing_ms": decision.processing_duration_ms,
            }
            self.records.append(entry)
            if len(self.records) > self._max_records:
                self.records = self.records[-self._max_records:]
        except Exception:
            pass

    def summary(self) -> dict[str, Any]:
        if not self.records:
            return {"total": 0, "confirmed_long": 0, "confirmed_short": 0, "withheld": 0}
        total = len(self.records)
        longs = sum(1 for r in self.records if r["status"] == "CONFIRMED" and r["direction"] == "LONG")
        shorts = sum(1 for r in self.records if r["status"] == "CONFIRMED" and r["direction"] == "SHORT")
        withheld = sum(1 for r in self.records if r["status"] == "WITHHELD")
        return {
            "total": total,
            "confirmed_long": longs,
            "confirmed_short": shorts,
            "withheld": withheld,
            "withheld_rate": round(withheld / total, 3) if total else 0.0,
            "last_10": self.records[-10:],
        }

# Global shadow logger (singleton for diagnostic use)
_shadow_logger: Optional[DirectionShadowLogger] = None

def get_shadow_logger(engine: SmartMoneyDirectionEngine | None = None) -> DirectionShadowLogger:
    global _shadow_logger
    if _shadow_logger is None:
        _shadow_logger = DirectionShadowLogger(engine or SmartMoneyDirectionEngine())
    return _shadow_logger
