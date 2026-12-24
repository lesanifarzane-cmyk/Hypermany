from types import SimpleNamespace


def test_chart_footer_prefers_real_artifact_signal_id_over_public_code():
    from bot.messages_v7 import _artifact_signal_id, _public_code

    candidate = SimpleNamespace(
        signal_id="viva-DOT-SW-TECHCLAS-11300928-1E58",
        metadata={"public_code": "VIVA-TECHCLASSIC-T750721"},
    )
    assert _public_code(candidate) == "VIVA-TECHCLASSIC-T750721"
    assert _artifact_signal_id(candidate) == \
        "viva-DOT-SW-TECHCLAS-11300928-1E58"


def test_chart_footer_replay_can_name_explicit_registry_artifact_id():
    from bot.messages_v7 import _artifact_signal_id

    candidate = SimpleNamespace(
        signal_id="VIVA-TECHCLASSIC-T750721",
        metadata={
            "public_code": "VIVA-TECHCLASSIC-T750721",
            "artifact_signal_id": "viva-DOT-SW-TECHCLAS-11300928-1E58",
        },
    )
    assert _artifact_signal_id(candidate) == \
        "viva-DOT-SW-TECHCLAS-11300928-1E58"
