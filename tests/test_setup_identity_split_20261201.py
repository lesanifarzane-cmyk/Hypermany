"""Public names, native strategy variants and channel ownership never mix."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from analysis.setup_identity import (
    canonicalize_candidate_identity,
    identity_contract,
    native_strategy_variant,
    public_board_name,
    public_setup_name,
    uses_viva_state_machine,
)


@pytest.mark.parametrize(
    ("setup", "board", "variant"),
    [
        ("PINVAL", "Pinval", "PINVAL_NATIVE"),
        ("ALBROX", "Alborox-TLB", "ALBROX_NATIVE"),
        ("TLBREAK", "Alborox-TLB", "TLBREAK_NATIVE"),
        ("TECHCLASSIC", "TECE", "TECHCLASSIC_NATIVE"),
    ],
)
def test_exact_public_names_and_native_variants(setup, board, variant):
    assert public_board_name(setup) == board
    assert native_strategy_variant(setup) == variant


def test_legacy_shared_variant_is_normalized_by_setup_owner_not_routed_by_alias():
    rows = []
    for setup in ("PINVAL", "ALBROX", "TLBREAK", "TECHCLASSIC"):
        row = SimpleNamespace(
            setup_code=setup,
            metadata={"strategy_variant": "VIVA_TLBREAK"},
        )
        canonicalize_candidate_identity(row)
        assert row.metadata["strategy_variant"] == native_strategy_variant(setup)
        assert row.metadata["public_family"] == public_setup_name(setup)
        assert row.metadata["public_board"] == public_board_name(setup)
        assert row.metadata["legacy_strategy_variant"] == "VIVA_TLBREAK"
        assert uses_viva_state_machine(row)
        assert identity_contract(row) == (True, "")
        rows.append(row)
    assert len({row.metadata["strategy_variant"] for row in rows}) == 4


def test_cross_setup_native_variant_fails_closed():
    row = SimpleNamespace(
        setup_code="TECHCLASSIC",
        metadata={"strategy_variant": "TLBREAK_NATIVE",
                  "public_family": "TECE"},
    )
    ok, reason = identity_contract(row)
    assert not ok
    assert reason.startswith("SETUP_VARIANT_MISMATCH:TECHCLASSIC")


def test_public_badges_preserve_subsetup_identity_while_using_three_board_names(
        monkeypatch):
    import bot.messages_v7 as messages

    monkeypatch.setattr(messages, "CHAT_ID_SWING_SHORT", "short")
    monkeypatch.setattr(messages, "CHAT_ID_SWING_MID", "mid")
    monkeypatch.setattr(messages, "CHAT_ID_SWING_LONG", "long")

    expected = {
        "PINVAL": ("Pinval", "short"),
        "ALBROX": ("Alborox-TLB", "mid"),
        "TLBREAK": ("Alborox-TLB", "mid"),
        "TECHCLASSIC": ("TECE", "long"),
    }
    badges = {}
    for setup, (board, route) in expected.items():
        candidate = SimpleNamespace(setup_code=setup, metadata={})
        identity = messages._setup_identity(candidate)
        badges[setup] = identity["brand"]
        assert identity["board"] == board
        assert messages._setup_announce_channel(setup) == route
    assert "ALBROX" in badges["ALBROX"]
    assert "TLBREAK" in badges["TLBREAK"]
    assert badges["ALBROX"] != badges["TLBREAK"]
    assert "TECE" in badges["TECHCLASSIC"]
    assert "Pinval" in badges["PINVAL"]


def test_public_ids_use_requested_names_without_merging_albrox_and_tlbreak():
    from analysis.models import generate_viva_public_code

    pinval = generate_viva_public_code("PINVAL")
    albrox = generate_viva_public_code("ALBROX")
    tlbreak = generate_viva_public_code("TLBREAK")
    tece = generate_viva_public_code("TECHCLASSIC")
    assert pinval.startswith("VIVA-PINVAL-K")
    assert albrox.startswith("VIVA-ALBROX-K")
    assert tlbreak.startswith("VIVA-ALBOROX-TLB-K")
    assert tece.startswith("VIVA-TECE-T")
    assert albrox.split("-K", 1)[0] != tlbreak.split("-K", 1)[0]


def test_active_detectors_no_longer_assign_shared_variant_literal():
    root = Path(__file__).parents[1]
    sources = "\n".join(
        (root / rel).read_text(encoding="utf-8")
        for rel in (
            "analysis/pattern_engine.py",
            "analysis/setups_experimental.py",
            "bot/messages_v7.py",
        )
    )
    assert '"strategy_variant": "VIVA_TLBREAK"' not in sources
    assert '"strategy_variant":"VIVA_TLBREAK"' not in sources
    assert "canonicalize_candidate_identity(candidate)" in (
        root / "database" / "repository_v7.py").read_text(encoding="utf-8")
    assert "canonicalize_candidate_identity(candidate)" in (
        root / "database" / "candidate_store.py").read_text(encoding="utf-8")
