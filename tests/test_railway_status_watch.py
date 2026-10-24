from pathlib import Path

import pytest

from ops.railway.watch_status import (
    active_incident_text,
    signup_block_reason,
    status_fields,
    telegram_text,
    write_github_output,
)


def test_unstable_incident_is_not_ready():
    fields = status_fields({
        "isStable": False,
        "incident": {
            "id": "QH8L8B3E",
            "message": "Railway Platform Outage",
            "status": "IDENTIFIED",
            "url": "https://status.railway.com/incident/QH8L8B3E",
        },
        "maintenance": None,
    })
    assert fields["stable"] == "false"
    assert fields["ready"] == "false"
    assert fields["incident_id"] == "QH8L8B3E"


def test_stable_without_maintenance_or_signup_notice_is_ready():
    fields = status_fields(
        {"isStable": True, "incident": None, "maintenance": None},
        'activeIncidents:$R[1]=[]',
    )
    assert fields["stable"] == "true"
    assert fields["signup_blocked"] == "false"
    assert fields["ready"] == "true"


def test_stable_core_is_not_ready_while_new_signups_remain_paused():
    fields = status_fields(
        {"isStable": True, "incident": None, "maintenance": None},
        "New signups also remain temporarily paused while we support existing customers.",
    )
    assert fields["stable"] == "true"
    assert fields["signup_blocked"] == "true"
    assert fields["ready"] == "false"
    assert "signups" in fields["signup_block_reason"].lower()


def test_reopened_wording_does_not_match_a_blocker():
    text = "Station is online and new signups have reopened for all customers."
    assert signup_block_reason(text) == ""


def test_maintenance_keeps_migration_paused():
    fields = status_fields({
        "isStable": True,
        "incident": None,
        "maintenance": {"id": "maint-1"},
    })
    assert fields["ready"] == "false"


def test_only_rendered_latest_update_is_examined_not_old_updates_or_history():
    page = (
        '<div><span>LATEST</span><p>Station remains down, but new signups have reopened.</p></div>'
        'activeIncidents:$R[1]=[$R[2]={updates:['
        '{message:"new signups were paused",createdAt:"2026-10-23"},'
        '{message:"new signups have reopened",createdAt:"2026-10-24"}]}]'
        ',recentIncidents:$R[3]=[$R[4]={message:"registration was disabled"}] suffix'
    )
    active = active_incident_text(page)
    assert "have reopened" in active
    assert "were paused" not in active
    assert "was disabled" not in active
    assert signup_block_reason(active) == ""


def test_empty_active_incident_collection_is_ready_text():
    page = "prefix activeIncidents:$R[1]=[],recentIncidents:$R[2]=[] suffix"
    assert active_incident_text(page) == ""


def test_status_page_format_change_fails_closed():
    with pytest.raises(RuntimeError, match="activeIncidents"):
        active_incident_text("ordinary HTML without the serialized oracle")


def test_github_output_is_single_line_and_message_describes_dispatch(tmp_path: Path):
    out = tmp_path / "output.txt"
    fields = {
        "ready": "false",
        "incident_message": "line one\nline two",
        "incident_id": "QH8L8B3E",
        "incident_status": "IDENTIFIED",
        "incident_url": "https://status.railway.com/incident/QH8L8B3E",
    }
    write_github_output(str(out), fields)
    assert "incident_message=line one line two\n" in out.read_text()
    assert "Zaramonad1" in telegram_text(fields)
    assert "release" in telegram_text(fields)
