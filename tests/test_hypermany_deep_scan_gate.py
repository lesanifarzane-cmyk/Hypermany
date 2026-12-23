"""Hypermany cost gate: the broad setup deep scan is off by default."""
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _helper_src():
    src = (ROOT / "main.py").read_text(encoding="utf-8")
    m = re.search(r"def _setup_deep_scan_enabled\(\) -> bool:.*?\n\n\n",
                  src, re.S)
    assert m, "gate helper missing"
    return m.group(0)


def _load(env_value):
    ns = {"os": os}
    old = os.environ.pop("SETUP_DEEP_SCAN_ENABLED", None)
    try:
        if env_value is not None:
            os.environ["SETUP_DEEP_SCAN_ENABLED"] = env_value
        exec(_helper_src(), ns)
        return ns["_setup_deep_scan_enabled"]()
    finally:
        os.environ.pop("SETUP_DEEP_SCAN_ENABLED", None)
        if old is not None:
            os.environ["SETUP_DEEP_SCAN_ENABLED"] = old


def test_default_is_off():
    assert _load(None) is False


def test_only_explicit_truthy_values_enable():
    assert _load("1") is True
    assert _load("on") is True
    assert _load("0") is False
    assert _load("") is False
    assert _load("maybe") is False


def test_launch_discovery_checks_gate_first():
    src = (ROOT / "main.py").read_text(encoding="utf-8")
    i = src.index("def _launch_discovery(trigger: str) -> bool:")
    body = src[i:i + 400]
    assert body.index("_setup_deep_scan_enabled()") < body.index("started_at")
