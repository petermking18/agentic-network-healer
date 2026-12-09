import json
import logging
from types import SimpleNamespace
from typing import cast

import pytest
from nornir.core.task import Task

from controller.monitoring.gatekeeper import HealthSignal
from controller.transports.probes import probe_device
from controller.tools.traffic_engineering import (
    TrafficEngineeringTools,
)
from shared.ospf_overrides import load_ospf_overrides, save_ospf_overrides
from shared.probes import ProbeResult, parse_ping_output


class FakeHostResult(list):
    """Represent a successful one-host Nornir task result."""

    failed = False


class FakeNornir:
    """Capture guarded OSPF mutations and provide inventory baseline costs."""

    def __init__(self):
        """Create a small multi-router inventory fixture."""
        hosts = {}
        for device, interface in (
            ("R1", "eth3"),
            ("R2", "eth2"),
            ("R3", "eth2"),
            ("R3", "eth3"),
            ("R4", "eth2"),
            ("R4", "eth3"),
        ):
            host = hosts.setdefault(
                device,
                SimpleNamespace(data={"interfaces": {}}),
            )
            host.data["interfaces"][interface] = {"ospf_cost": 10}
        self.inventory = SimpleNamespace(
            hosts=hosts
        )
        self.selected_device = None
        self.cost_changes = []

    def filter(self, name):
        """Select one router for the following Nornir operation."""
        self.selected_device = name
        return self

    def run(self, task, **kwargs):
        """Record one OSPF cost change and return a Nornir-shaped result."""
        if kwargs.get("interface"):
            self.cost_changes.append(
                (self.selected_device, kwargs["interface"], kwargs["cost"])
            )
        return {
            self.selected_device: FakeHostResult(
                [SimpleNamespace(result="ok", failed=False)]
            )
        }


def make_signal(loss=30.0):
    """Create a probe alert for an inventory-defined endpoint flow."""
    return HealthSignal(
        source="probe",
        device="R1",
        packet_loss_pct=loss,
        source_host="h1a",
        target_host="h3a",
        target_ip="10.0.33.31",
    )


def test_inspect_links_reports_inventory_peers_without_fixed_topology(monkeypatch):
    """Report generic inventory-derived peer observations and costs."""
    nr = FakeNornir()
    nr.inventory.hosts["R1"].data["interfaces"]["eth3"]["network"] = "10.0.14.0/30"
    nr.inventory.hosts["R1"].data["interfaces"]["eth3"]["ip"] = "10.0.14.1/30"
    nr.inventory.hosts["R4"] = SimpleNamespace(data={"interfaces": {"eth3": {
        "ip": "10.0.14.2/30", "network": "10.0.14.0/30", "ospf_cost": 10,
    }}})
    tools = TrafficEngineeringTools(nr)

    monkeypatch.setattr(tools, "_probe_peer", lambda device, interface, target: {
        "device": device,
        "interface": interface,
        "target": target,
        "healthy": True,
        "detail": "peer probe",
    })

    observation = json.loads(tools.inspect_links())

    assert observation["links"]
    assert all(link["baseline_cost"] == 10 for link in observation["links"])
    assert all(link["peer_device"] for link in observation["links"])


def test_generic_ospf_cost_change_persists_after_success(tmp_path):
    """Persist one inventory-validated OSPF override after device success."""
    nr = FakeNornir()
    state_path = tmp_path / "overrides.json"
    tools = TrafficEngineeringTools(nr, state_path=state_path)
    tools.begin(make_signal())

    report = tools.set_ospf_interface_cost("R2", "eth2", 100)

    assert "cost to 100" in report
    assert nr.cost_changes == [("R2", "eth2", 100)]
    override = load_ospf_overrides(state_path)["R2"]["eth2"]
    assert override["baseline_cost"] == 10
    assert override["status"] == "pending_apply"


def test_ospf_cost_transition_is_persisted_before_device_change(tmp_path, monkeypatch):
    """Expose pending desired state before the device can report the new cost."""
    nr = FakeNornir()
    state_path = tmp_path / "overrides.json"
    tools = TrafficEngineeringTools(nr, state_path=state_path)
    tools.begin(make_signal())
    original_run = nr.run
    observed = {}

    def run_with_pending_state(*args, **kwargs):
        observed.update(load_ospf_overrides(state_path)["R2"]["eth2"])
        return original_run(*args, **kwargs)

    monkeypatch.setattr(nr, "run", run_with_pending_state)

    tools.set_ospf_interface_cost("R2", "eth2", 100)

    assert observed["status"] == "pending_apply"
    assert observed["cost"] == 100


def test_failed_ospf_cost_change_restores_previous_override(tmp_path, monkeypatch):
    """Restore the prior desired state when the device rejects a cost change."""
    nr = FakeNornir()
    nr.filter(name="R2")
    state_path = tmp_path / "overrides.json"
    previous = {
        "baseline_cost": 10,
        "cost": 50,
        "status": "active",
    }
    save_ospf_overrides({"R2": {"eth2": previous}}, state_path)
    tools = TrafficEngineeringTools(nr, state_path=state_path)

    def failed_run(*args, **kwargs):
        result = FakeHostResult([SimpleNamespace(result="rejected", failed=True)])
        result.failed = True
        return {"R2": result}

    monkeypatch.setattr(nr, "run", failed_run)

    report = tools.set_ospf_interface_cost("R2", "eth2", 100)

    assert "ERROR: Failed to set" in report
    assert load_ospf_overrides(state_path)["R2"]["eth2"] == previous


def test_baseline_cost_reset_stays_pending_until_verification(tmp_path):
    """Keep the shared desired state aligned until the baseline is verified."""
    nr = FakeNornir()
    state_path = tmp_path / "overrides.json"
    save_ospf_overrides(
        {"R2": {"eth2": {"baseline_cost": 10, "cost": 100, "status": "active"}}},
        state_path,
    )
    tools = TrafficEngineeringTools(nr, state_path=state_path)
    tools.begin(make_signal())

    report = tools.set_ospf_interface_cost("R2", "eth2", 10)

    assert "baseline cost 10" in report
    assert nr.cost_changes == [("R2", "eth2", 10)]
    assert load_ospf_overrides(state_path)["R2"]["eth2"]["status"] == "pending_clear"


def test_recovery_cannot_clear_another_flows_ospf_override(tmp_path):
    """Protect an active route override from another flow's recovery check."""
    nr = FakeNornir()
    state_path = tmp_path / "overrides.json"
    previous = {
        "interface": "eth3",
        "baseline_cost": 10,
        "cost": 1000,
        "status": "active",
        "source_host": "h1b",
        "target_ip": "10.0.33.31",
    }
    save_ospf_overrides({"R1": {"eth3": previous}}, state_path)
    tools = TrafficEngineeringTools(nr, state_path=state_path)
    tools.begin(make_signal(), recovery=True)

    report = tools.set_ospf_interface_cost("R1", "eth3", 10)

    assert report.startswith("ERROR: Recovery cannot clear")
    assert nr.cost_changes == []
    assert load_ospf_overrides(state_path)["R1"]["eth3"] == previous


def test_ospf_cost_change_rejects_unknown_interface_and_invalid_cost(tmp_path):
    """Reject values outside the inventoried device and cost constraints."""
    tools = TrafficEngineeringTools(FakeNornir(), state_path=tmp_path / "overrides.json")

    assert "not an inventoried OSPF interface" in tools.set_ospf_interface_cost("R1", "eth1", 20)
    assert "integer between 1 and 65535" in tools.set_ospf_interface_cost("R2", "eth2", 0)


def test_has_overrides_reports_active_state(tmp_path):
    """Expose persisted desired-state so the monitor can ask for recovery review."""
    state_path = tmp_path / "overrides.json"
    save_ospf_overrides({"R2": {"eth2": {"cost": 100, "status": "active"}}}, state_path)
    tools = TrafficEngineeringTools(FakeNornir(), state_path=state_path)

    assert tools.has_overrides()


def test_has_overrides_for_probe_matches_only_the_persisted_flow(tmp_path):
    """Match restart recovery checks to the endpoint pair that owns the override."""
    state_path = tmp_path / "overrides.json"
    save_ospf_overrides(
        {
            "R2": {
                "eth2": {
                    "cost": 100,
                    "status": "active",
                    "source_host": "h1a",
                    "target_ip": "10.0.33.31",
                }
            }
        },
        state_path,
    )
    tools = TrafficEngineeringTools(FakeNornir(), state_path=state_path)

    assert tools.has_overrides_for_probe(make_signal())
    assert not tools.has_overrides_for_probe(
        HealthSignal(
            source="probe",
            device="end-to-end",
            source_host="h1b",
            target_ip="10.0.33.31",
        )
    )


def test_pending_override_activation_is_not_a_safety_state_machine(tmp_path):
    """Keep persisted override transitions limited to explicit tool actions."""
    state_path = tmp_path / "overrides.json"
    tools = TrafficEngineeringTools(FakeNornir(), state_path=state_path)
    tools.begin(make_signal())

    result = tools.set_ospf_interface_cost("R2", "eth2", 100)

    assert "cost to 100" in result
    assert load_ospf_overrides(state_path)["R2"]["eth2"]["status"] == "pending_apply"


def test_override_state_is_not_reconciled_automatically_at_startup(tmp_path):
    """Leave restart recovery decisions to the agent-led workflow."""
    state_path = tmp_path / "overrides.json"
    save_ospf_overrides({}, state_path)

    tools = TrafficEngineeringTools(FakeNornir(), state_path=state_path)

    assert not tools.has_overrides()


def test_traffic_agent_rejects_probe_outside_endpoint_inventory(tmp_path):
    """Reject probe scopes that are not present in the endpoint inventory."""
    tools = TrafficEngineeringTools(FakeNornir(), state_path=tmp_path / "overrides.json")

    with pytest.raises(ValueError, match="not present in network/endpoints.yaml"):
        tools.begin(
            HealthSignal(
                source="probe",
                device="R1",
                source_host="h9a",
                target_host="h1a",
                target_ip="10.0.11.11",
            )
        )


@pytest.mark.parametrize(
    ("platform", "expected_commands"),
    [
        (
            "srlinux",
            [
                "environment cli-engine type advanced",
                "ping 10.0.23.2 -c 5 network-instance default",
            ],
        ),
        ("eos", ["enable", "ping 10.0.23.2 repeat 5"]),
    ],
)
def test_direct_peer_probe_uses_vendor_cli_syntax(monkeypatch, platform, expected_commands):
    """Use the CLI form verified against each vendor's running lab image."""
    calls = {}

    class FakeSession:
        """Record commands sent through the Netmiko session."""

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def send_commands(self, commands, read_timeout):
            calls["commands"] = commands
            calls["read_timeout"] = read_timeout
            return "5 packets transmitted, 5 received, 0% packet loss"

    monkeypatch.setattr(
        "controller.transports.probes.NetmikoSession",
        lambda task: FakeSession(),
    )
    task = SimpleNamespace(host=SimpleNamespace(platform=platform))

    result = probe_device(cast(Task, task), "10.0.23.2")

    assert calls["commands"] == expected_commands
    assert calls["read_timeout"] == 20
    assert result.result.is_healthy()


def test_end_to_end_verification_uses_host_traceroute(tmp_path, monkeypatch):
    """Measure endpoint loss and retain generic traceroute evidence."""
    calls = {}

    monkeypatch.setattr(
        "controller.tools.traffic_engineering.run_host_ping_probe",
        lambda source, target, identifier: calls.update(
            ping=(source, target, identifier)
        ) or ProbeResult(target, 5, 5, 0.0, 2.0),
    )
    monkeypatch.setattr(
        "controller.tools.traffic_engineering.run_host_traceroute",
        lambda source, target: calls.update(trace=(source, target)) or "trace evidence",
    )
    tools = TrafficEngineeringTools(FakeNornir(), state_path=tmp_path / "overrides.json")

    result = tools.verify_end_to_end_path("h1a", "10.0.33.31")

    assert result["healthy"] is True
    assert result["rtt_ms"] == 2.0
    assert calls["ping"] == ("h1a", "10.0.33.31", 4243)
    assert calls["trace"] == ("h1a", "10.0.33.31")


def test_shared_ping_parser_handles_network_device_success_rate():
    """Normalize a vendor summary into the same result used for Linux pings."""
    result = parse_ping_output("Success rate is 80 percent (4/5)", "10.0.23.2")

    assert result.transmitted == 5
    assert result.received == 4
    assert result.packet_loss_pct == 20