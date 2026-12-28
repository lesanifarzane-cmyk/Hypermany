"""Dedicated public-ID engine (owner unique-ID law, 2026-12-29).

Every confirmation / hit / final card carries ONE public ID that is
minted exactly once, ever, from an atomic DB sequence and can never
be reissued.  Formats (owner rule):

    futures : ``VIVA-VSM-F######``
    spot    : ``VIVA-VSMS-P######``

Six digits, each 1-9, no two ADJACENT digits equal, and the whole
six-digit block unique per sequence value (bijective encoding of the
monotonic sequence): digit 1 takes 9 values, each following digit
takes the 8 values different from its predecessor -> 9 * 8**5 =
294,912 distinct codes per series.  Exceeding the capacity raises
instead of ever wrapping/reusing a code (a withheld card is infinitely
better than a duplicate ID cross-linking two positions).

Legacy ``VIVA-HYMY-...`` codes minted before 2026-12-29 stay valid
strings for already-open positions; this engine mints NEW codes only.
No other code path may invent IDs (time-based, hashed or random
fallbacks were the cross-link source and are removed).
"""
from __future__ import annotations

import re
import threading

FUTURES_PREFIX = "VIVA-VSM-F"
SPOT_PREFIX = "VIVA-VSMS-P"

_PREFIX_BY_SERIES = {"F": FUTURES_PREFIX, "P": SPOT_PREFIX}
_NEW_ID_RE = re.compile(r"^VIVA-(?:VSM-F|VSMS-P)([1-9]{6})$")

#: 9 * 8**5 -- hard capacity per series; beyond this we refuse (never reuse).
MAX_SEQ_PER_SERIES = 9 * 8**5


def series_for_market(market: str) -> str:
    """Map any lane/market label onto the new series letter."""
    m = str(market or "").strip().upper()
    if m in {"SPOT", "SPOT_HUNTER", "VSMS"}:
        return "P"
    return "F"


def encode_digits(seq: int) -> str:
    """Sequence (1-based) -> six digits 1-9, no adjacent repeats.

    Bijective: d1 = 1 + v%9, then each next digit is the r-th digit
    (r = v%8) of the ascending list of digits 1-9 excluding the
    previous digit.  Decoding is the exact inverse (see ``decode_digits``).
    """
    v = int(seq) - 1
    if v < 0 or v >= MAX_SEQ_PER_SERIES:
        raise ValueError(f"public-id sequence out of range: {seq!r}")
    digits = [1 + (v % 9)]
    v //= 9
    for _ in range(5):
        r = v % 8
        v //= 8
        prev = digits[-1]
        candidates = [d for d in range(1, 10) if d != prev]
        digits.append(candidates[r])
    return "".join(str(d) for d in digits)


def decode_digits(digits: str) -> int:
    """Inverse of :func:`encode_digits` (returns the 1-based sequence)."""
    ds = [int(c) for c in str(digits or "")]
    if len(ds) != 6 or any(d < 1 or d > 9 for d in ds):
        raise ValueError(f"bad public-id digits: {digits!r}")
    if any(ds[i] == ds[i - 1] for i in range(1, 6)):
        raise ValueError(f"adjacent-equal public-id digits: {digits!r}")
    # r_i (index of d_i among digits != d_{i-1}) rebuilds the higher
    # part by Horner from the most significant digit: v1 = r2 + 8*r3
    # + 64*r4 + 512*r5 + 4096*r6; then v0 = (d1 - 1) + 9*v1.
    v = 0
    for i in range(5, 0, -1):
        prev = ds[i - 1]
        candidates = [d for d in range(1, 10) if d != prev]
        v = v * 8 + candidates.index(ds[i])
    return (ds[0] - 1) + 9 * v + 1


def format_public_id(seq: int, series: str) -> str:
    """Full public ID for a sequence value in the F or P series."""
    prefix = _PREFIX_BY_SERIES.get(str(series or "F").strip().upper())
    if prefix is None:
        raise ValueError(f"unknown public-id series: {series!r}")
    return f"{prefix}{encode_digits(int(seq))}"


def is_new_public_id(code: str) -> bool:
    """True when ``code`` is a new-engine ID (either series)."""
    return bool(_NEW_ID_RE.match(str(code or "").strip()))


def parse_public_id(code: str) -> tuple[str, int] | None:
    """``("F"|"P", seq)`` for a new-engine ID, else None (legacy)."""
    m = _NEW_ID_RE.match(str(code or "").strip())
    if not m:
        return None
    series = "P" if str(code).startswith(SPOT_PREFIX) else "F"
    try:
        return series, decode_digits(m.group(1))
    except ValueError:
        return None


class CodeLedger:
    """In-process novelty guard around an allocator callable.

    The DB sequence is the cross-process guarantee; this ledger is the
    second wall inside one process: every minted code is registered
    and a duplicate (or empty/malformed) result raises instead of
    being handed to a card builder.
    """

    def __init__(self, allocator):
        self._allocator = allocator
        self._lock = threading.Lock()
        self._issued: set[str] = set()

    def mint(self) -> str:
        code = str(self._allocator() or "").strip()
        if not code:
            raise RuntimeError("public-id allocator returned empty code")
        with self._lock:
            if code in self._issued:
                raise RuntimeError(f"duplicate public id minted: {code}")
            self._issued.add(code)
        return code

    def register_existing(self, code: str) -> bool:
        """Remember a code minted elsewhere; False if already known."""
        code = str(code or "").strip()
        if not code:
            return False
        with self._lock:
            if code in self._issued:
                return False
            self._issued.add(code)
            return True

    def __len__(self) -> int:
        return len(self._issued)
