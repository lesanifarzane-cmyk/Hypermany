"""VIP universes (owner 2026-12-27 list, supplied 2026-12-29).

The VIP lane runs the EXACT VSM/VSMS rules (ALBROX chart, entries,
money, exits) but only for the owner's symbol list, and its
statistics are kept completely separate from the normal lanes in the
webapp.  Telegram routing: VIP confirmations go to the dedicated
VIP channels when configured (VIP_FUTURES_* / VIP_SPOT_* envs);
until the owner announces those channels they publish in the normal
VSM/VSMS channels carrying the «پوزیشن VIP VSM / VIP VSMS» header
label, and they NEVER mix into the normal spot channel once a VIP
spot channel is configured.

The owner's list (2026-12-29, duplicates removed; alias pairs such as
ASTER/ASTR and RENDER/RNDR both kept so either Ourbit symbol works).
To adjust: edit VIP_SYMBOLS (kv key ``sm_vip_symbols`` overrides this
list at runtime for the flow/spot tagging paths -- see
smart_money.owner_laws.load_vip_bases).
"""
from __future__ import annotations

# Owner VIP symbol list (supplied 2026-12-29).
VIP_SYMBOLS: tuple[str, ...] = (
    "STRKUSDT", "BLESSUSDT", "BTCUSDT", "XRPUSDT", "SOLUSDT", "ENAUSDT",
    "DOGEUSDT", "ETHUSDT", "ASTERUSDT", "ASTRUSDT", "FOLKSUSDT",
    "HOMEUSDT", "IRYSUSDT", "MNTUSDT", "NEARUSDT", "ARBUSDT", "CHZUSDT",
    "1INCHUSDT", "GRAMUSDT", "FILUSDT", "ICPUSDT", "HBARUSDT",
    "RENDERUSDT", "RNDRUSDT", "ENSUSDT", "SUSDT", "ONDOUSDT", "LDOUSDT",
    "ZKUSDT", "ZENUSDT", "SUIUSDT", "MONUSDT", "PLUMEUSDT", "PYTHUSDT",
    "LINKUSDT", "SHIBUSDT", "PEPEUSDT", "WLDUSDT", "KITEUSDT", "TIAUSDT",
)


def base_of(symbol: str) -> str:
    """BTCUSDT -> BTC (tolerant of bare bases and lowercase)."""
    s = str(symbol or "").strip().upper()
    if "/" in s or "_" in s or "-" in s:
        s = s.replace("/", "").replace("_", "").replace("-", "")
    return s[:-4] if s.endswith("USDT") and len(s) > 4 else s


def vip_set() -> set[str]:
    """Normalised VIP base-symbol set."""
    return {base_of(s) for s in VIP_SYMBOLS if base_of(s) and base_of(s) != "USDT"}


def is_vip(symbol: str) -> bool:
    return base_of(symbol) in vip_set()
