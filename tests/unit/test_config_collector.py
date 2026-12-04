from types import SimpleNamespace

import pytest

from collectors.config.config_collector.poller import (
    _eos_missing_lines,
    _srl_missing_lines,
    build_config_event,
    collect_config_events,
)
from collectors.config.config_collector.publisher import parse_devices


def test_eos_diff_finds_missing_desired_lines():
    rendered = """interface Ethernet2
 ip address 10.0.12.1/30
 ip ospf cost 10
exit
router ospf 1
 router-id 1.1.1.1
"""

    assert _eos_missing_lines(rendered, "interface Ethernet2\n ip address 10.0.12.1/30\n") == [
        "ip ospf cost 10",
        "router-id 1.1.1.1",
    ]


def test_srl_diff_finds_missing_desired_lines():
    rendered = """set / interface ethernet-1/3 subinterface 0 ipv4 address 10.0.12.2/30
set / network-instance default protocols ospf instance main router-id 2.2.2.2
"""

    assert _srl_missing_lines(rendered, "") == [
        "set / interface ethernet-1/3 subinterface 0 ipv4 address 10.0.12.2/30",
        "set / network-instance default protocols ospf instance main router-id 2.2.2.2",
    ]


def test_config_events_include_only_status_specific_fields():
    assert build_config_event("R1", "drift", "missing line", observed_at="now") == {
        "source": "config-collector",
        "device": "R1",
        "status": "drift",
        "observed_at": "now",
        "config_drift": "missing line",
    }
    assert build_config_event("R1", "error", error="timeout", observed_at="now")["error"] == "timeout"


def test_config_event_rejects_unknown_status():
    with pytest.raises(ValueError, match="Unsupported configuration status"):
        build_config_event("R1", "unknown")


def test_collect_config_events_distinguishes_drift_clean_and_error():
    class FakeTarget:
        def filter(self, **kwargs):
            return self

        def run(self, **kwargs):
            return {
                "R1": [SimpleNamespace(result="missing line", failed=False)],
                "R2": [SimpleNamespace(result="", failed=False)],
                "R3": [SimpleNamespace(result="timeout", failed=True)],
            }

    class FakeNornir:
        def filter(self, **kwargs):
            return FakeTarget()

    events = collect_config_events(FakeNornir())

    assert [(event["device"], event["status"]) for event in events] == [
        ("R1", "drift"),
        ("R2", "in_sync"),
        ("R3", "error"),
    ]
    assert events[0]["config_drift"] == "missing line"
    assert events[2]["error"] == "timeout"


def test_parse_devices_accepts_empty_and_comma_separated_values():
    assert parse_devices("") is None
    assert parse_devices("R1, R3") == ["R1", "R3"]