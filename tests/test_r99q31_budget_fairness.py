"""R99q31h — the cycle budget must not silently swallow a family's alerts.

His 10-20 funnel: `PINVAL seen=66 ready_new=4 pace=0 dup=4 budget=58`.
`ready_new=4` is the per-setup share; the other 58 were counted and DROPPED.
Two faults, both fixed here:

  1. the per-setup share was a hard wall with no second pass, so leftover cycle
     budget could never reach the family that still had demand;
  2. the budget branch did `continue` WITHOUT queueing the candidate, while the
     educate branch (R99q15) had always queued it — so a budget block was a
     ghost, not a deferral.

The process-local fair-share smoother remains, but durable volume is now owned
by the atomic five-slot per-setup/hour/kind cadence. Score 10 bypasses both.
"""
import re

SRC = open("main.py", encoding="utf-8").read()


def test_budget_ok_has_a_relaxed_mode_that_doubles_the_share():
    assert "def _budget_ok(cand, relaxed: bool = False) -> bool:" in SRC
    seg = SRC[SRC.index("def _budget_ok(cand"):SRC.index("def _educate(cand")]
    assert "_cap = _per_setup_cap * 2 if relaxed else _per_setup_cap" in seg
    assert "_setup_used.get(_sc, 0) >= _cap" in seg


def test_the_sweep_still_uses_the_strict_share():
    assert "if not _is_watch and not _budget_ok(cand, relaxed):" in SRC
    # the strict call is the one reached without the flag
    assert "_budget_ok(candidate)" in SRC


def test_a_budget_block_queues_the_candidate_for_retry():
    i = SRC.index('_t(candidate)["budget_deferred"]')
    seg = SRC[i:i + 900]
    assert "_deferred_edu.append(" in seg, "a budget block must not drop the candidate"


def test_the_retry_pass_is_the_relaxed_one():
    assert "_educate(_dc, _dfr, relaxed=True)" in SRC


def test_the_atomic_hourly_boundary_is_inside_educate_for_every_pass():
    """Strict and relaxed passes call one sender, so neither can bypass quota."""
    educate = SRC[SRC.index("def _educate(cand"):SRC.index("# Observability only")]
    assert "reserve_publication(cand, \"alert\")" in educate
    assert "commit_publication" not in educate  # shared settlement helper owns it
    assert "_settle_publication_cadence(" in educate
    assert "_educate(_dc, _dfr, relaxed=True)" in SRC


def test_score_ten_bypasses_the_process_local_smoother_too():
    budget = SRC[SRC.index("def _budget_ok(cand"):SRC.index("def _educate(cand")]
    assert "_score10_cadence_bypass(cand)" in budget
    assert "return True" in budget


def test_a_retry_never_spends_the_retired_legacy_books():
    i = SRC.index('stats["edu_retry_posted"]')
    seg = SRC[i:i + 900]
    assert "spend_publish_licence(" not in seg
    assert "_educate owns the same atomic reservation/commit boundary" in seg


def test_only_the_unchanged_spot_lane_keeps_the_weekly_wallet():
    assert SRC.count("weekly_licence_incr(") == 1
    assert SRC.count("weekly_licence_ok(") == 1
    assert "_tier99j.weekly_licence_ok(" not in SRC
