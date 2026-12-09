from types import SimpleNamespace
from typing import cast

from nornir.core import Nornir
from nornir.core.task import Task
import pytest

from collectors.config.config_collector.poller import (
    _eos_missing_lines,
    _srl_missing_lines,
    build_config_event,
    check_config_diff,
    collect_config_events,
    render_desired,
)
from collectors.config.config_collector.publisher import (
    confirm_config_drift,
    parse_devices,
)
from shared.ospf_overrides import resolve_host_data, save_ospf_overrides


def test_eos_diff_finds_missing_desired_lines():
    rendered = """interface Ethernet2
 ip address 10.0.12.1/30
 ip ospf cost 10
exit
router ospf 1
 router-id 1.1.1.1
"""

    assert _eos_missing_lines(rendered, "interface Ethernet2\n ip address 10.0.12.1/30\n") == [
        "interface ethernet2: ip ospf cost 10",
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


def test_config_collector_suppresses_only_transitioning_ospf_cost():
    """Keep unrelated OSPF drift visible while a runtime override is changing."""
    eos_rendered = """
interface Ethernet2
 ip ospf cost 1000
exit
interface Ethernet3
 ip ospf cost 20
exit
"""
    srl_rendered = """
set / network-instance default protocols ospf instance main area 0.0.0.0 interface ethernet-1/2.0 metric 1000
set / network-instance default protocols ospf instance main area 0.0.0.0 interface ethernet-1/3.0 metric 20
"""

    assert _eos_missing_lines(eos_rendered, "", {"eth2"}) == [
        "interface ethernet3: ip ospf cost 20"
    ]
    assert _srl_missing_lines(srl_rendered, "", {"eth2"}) == [
        "set / network-instance default protocols ospf instance main area 0.0.0.0 interface ethernet-1/3.0 metric 20"
    ]


def test_config_collector_uses_one_override_snapshot_during_transition(monkeypatch):
    """Avoid false drift when an override changes state during a config poll."""
    overrides = {
        "R4": {
            "eth3": {
                "baseline_cost": 10,
                "cost": 1000,
                "status": "pending_clear",
            }
        }
    }
    load_calls = []

    def load_overrides():
        """Return pending state once, then simulate its removal mid-poll."""
        load_calls.append(None)
        return overrides if len(load_calls) == 1 else {}

    host_data = {
        "role": "router",
        "router_id": "4.4.4.4",
        "ospf_area": "0.0.0.0",
        "interfaces": {
            "eth2": {"ip": "10.0.34.1/30", "ospf_cost": 10},
            "eth3": {"ip": "10.0.14.2/30", "ospf_cost": 10},
        },
    }
    host = SimpleNamespace(
        name="R4",
        platform="srlinux",
        data=host_data,
        get=lambda key, default=None: {"template_prefix": "srlinux"}.get(key, default),
    )

    monkeypatch.setattr(
        "collectors.config.config_collector.poller.load_ospf_overrides",
        load_overrides,
    )
    monkeypatch.setattr(
        "collectors.config.config_collector.poller._send_commands",
        lambda *args, **kwargs: "running config",
    )
    monkeypatch.setattr(
        "collectors.config.config_collector.poller._srl_missing_lines",
        lambda rendered, running, ignored: ["metric drift"] if "eth3" not in ignored else [],
    )

    result = check_config_diff(cast(Task, SimpleNamespace(host=host)))

    assert result.result == ""
    assert len(load_calls) == 1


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
        def filter(self, **_kwargs):
            del _kwargs
            return self

        def run(self, **_kwargs):
            del _kwargs
            return {
                "R1": [SimpleNamespace(result="missing line", failed=False)],
                "R2": [SimpleNamespace(result="", failed=False)],
                "R3": [SimpleNamespace(result="timeout", failed=True)],
            }

    class FakeNornir:
        def filter(self, **_kwargs):
            del _kwargs
            return FakeTarget()

    events = collect_config_events(cast(Nornir, FakeNornir()))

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


def test_config_drift_requires_same_diff_in_consecutive_polls():
    pending = {}
    drift = {
        "device": "R1",
        "status": "drift",
        "config_drift": "missing line",
    }
    in_sync = {"device": "R1", "status": "in_sync"}

    assert confirm_config_drift([drift], pending) == []
    assert confirm_config_drift([in_sync], pending) == [in_sync]
    assert confirm_config_drift([drift], pending) == []
    assert confirm_config_drift([drift], pending) == [drift]


def test_ospf_overrides_resolve_active_and_pending_clear_costs(tmp_path):
    """Render active costs as desired and baseline costs while clearing."""
    state_path = tmp_path / "ospf-overrides.json"
    save_ospf_overrides(
        {
            "R2": {
                "eth2": {"baseline_cost": 10, "cost": 1000, "status": "active"}
            },
            "R3": {
                "eth2": {"baseline_cost": 10, "cost": 1000, "status": "pending_clear"}
            },
        },
        state_path,
    )
    from shared.ospf_overrides import load_ospf_overrides

    overrides = load_ospf_overrides(state_path)
    original = {"interfaces": {"eth2": {"ospf_cost": 10}}}

    assert resolve_host_data("R2", original, overrides)["interfaces"]["eth2"]["ospf_cost"] == 1000
    assert resolve_host_data("R3", original, overrides)["interfaces"]["eth2"]["ospf_cost"] == 10
    assert original["interfaces"]["eth2"]["ospf_cost"] == 10


def test_config_collector_renders_active_ospf_override(tmp_path, monkeypatch):
    """Treat a temporary steering cost as desired configuration."""
    from pathlib import Path
    from types import SimpleNamespace

    from shared.ospf_overrides import save_ospf_overrides

    override_path = tmp_path / "overrides.json"
    save_ospf_overrides(
        {"R2": {"eth2": {"baseline_cost": 10, "cost": 1000, "status": "active"}}},
        override_path,
    )
    monkeypatch.setenv("OSPF_OVERRIDES_FILE", str(override_path))
    network_dir = Path(__file__).resolve().parents[2] / "network"
    monkeypatch.setenv("NETWORK_DIR", str(network_dir))
    host_data = {
        "role": "router",
        "router_id": "2.2.2.2",
        "ospf_area": "0.0.0.0",
        "interfaces": {"eth2": {"ip": "10.0.23.1/30", "ospf_cost": 10}},
    }
    host = SimpleNamespace(
        name="R2",
        data=host_data,
        get=lambda key, default=None: {"template_prefix": "srlinux"}.get(key, default),
    )

    rendered = render_desired(cast(Task, SimpleNamespace(host=host)))

    assert "interface ethernet-1/2.0 metric 1000" in rendered
    active_metric = next(line for line in rendered.splitlines() if " metric 1000" in line)
    running_config = """network-instance default {
 protocols {
  ospf {
   instance main {
    area 0.0.0.0 {
     interface ethernet-1/2.0 {
      metric 1000
     }
    }
   }
  }
 }
}
"""
    assert _srl_missing_lines(active_metric, running_config) == []
    assert host_data["interfaces"]["eth2"]["ospf_cost"] == 10


def test_config_collector_accepts_active_eos_ospf_override(tmp_path, monkeypatch):
    """Treat an active EOS cost override as desired state, not drift."""
    from pathlib import Path
    from types import SimpleNamespace

    override_path = tmp_path / "overrides.json"
    save_ospf_overrides(
        {"R1": {"eth3": {"baseline_cost": 10, "cost": 1000, "status": "active"}}},
        override_path,
    )
    monkeypatch.setenv("OSPF_OVERRIDES_FILE", str(override_path))
    monkeypatch.setenv("NETWORK_DIR", str(Path(__file__).resolve().parents[2] / "network"))
    host_data = {
        "role": "router",
        "router_id": "1.1.1.1",
        "ospf_area": "0.0.0.0",
        "interfaces": {
            "eth2": {"ip": "10.0.12.1/30", "network": "10.0.12.0/30", "ospf_cost": 10},
            "eth3": {"ip": "10.0.14.1/30", "network": "10.0.14.0/30", "ospf_cost": 10},
        },
    }
    host = SimpleNamespace(
        name="R1",
        data=host_data,
        get=lambda key, default=None: {"template_prefix": "eos"}.get(key, default),
    )

    rendered = render_desired(cast(Task, SimpleNamespace(host=host)))

    assert "interface Ethernet3" in rendered
    assert "ip ospf cost 1000" in rendered
    assert _eos_missing_lines(rendered, rendered) == []
    assert host_data["interfaces"]["eth3"]["ospf_cost"] == 10