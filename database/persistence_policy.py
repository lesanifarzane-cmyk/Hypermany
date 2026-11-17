"""Central candidate persistence policy.

OFF is still durable: identity, lifecycle, frozen geometry, Long/Short tool
levels/anchors, Telegram receipts and setup ownership remain in Postgres.
Only reproducible advisory analysis is omitted. Set VIVA_FULL_PERSISTENCE=1
to retain the complete candidate payload without a code change.
"""
from __future__ import annotations

import json
import os


_OFF_TRANSIENT_METADATA_KEYS = {
    "r28_execution", "r28_execution_error",
    "r29_execution", "r29_execution_error",
    "market_intelligence", "market_intelligence_error",
    "pattern_naming", "htf_edge_delta", "htf_edge_note",
    "money_management", "money_management_error",
}


def full_persistence_enabled() -> bool:
    return str(os.getenv("VIVA_FULL_PERSISTENCE", "0") or "0").strip().lower() in {
        "1", "true", "yes", "on"
    }


def serialize_candidate(candidate) -> str:
    """Serialize full in ON; preserve restart-critical state in economical OFF."""
    raw = candidate.to_json()
    if full_persistence_enabled():
        return raw
    try:
        payload = json.loads(raw)
        metadata = payload.get("metadata")
        if isinstance(metadata, dict):
            for key in _OFF_TRANSIENT_METADATA_KEYS:
                metadata.pop(key, None)
        market = payload.get("market")
        if isinstance(market, dict):
            market.pop("market_intelligence", None)
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)
    except Exception:
        # Fail closed on serialization policy errors: never drop the candidate.
        return raw
