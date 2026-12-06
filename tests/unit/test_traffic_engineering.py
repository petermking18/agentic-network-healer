import json
import logging
from types import SimpleNamespace
from typing import cast

import pytest
from nornir.core.task import Task

from controller.monitoring.gatekeeper import HealthSignal
from controller.tools.traffic_engineering import (
    TrafficEngineeringTools,
    _ping_is_healthy,
    _probe_device,
)
from shared.ospf_overrides import load_ospf_overrides, save_ospf_overrides


class FakeHostResult(list):
    """Represent a successful one-host Nornir task result."""

    failed = False


class FakeNornir:
    """Capture guarded OSPF mutations and provide inventory baseline costs."""

    def __init__(self):
        """Create the four router inventory entries used by the fixed scenario."""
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
    """Create the supported h1a-to-h3a probe alert."""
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


def test_baseline_cost_reset_removes_override(tmp_path):
    """Remove the override instead of persisting a baseline-state transition."""
    nr = FakeNornir()
    state_path = tmp_path / "overrides.json"
    tools = TrafficEngineeringTools(nr, state_path=state_path)
    tools.begin(make_signal())

    report = tools.set_ospf_interface_cost("R2", "eth2", 10)

    assert "baseline cost 10" in report
    assert nr.cost_changes == [("R2", "eth2", 10)]
    assert load_ospf_overrides(state_path) == {}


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
        "controller.tools.traffic_engineering.NetmikoSession",
        lambda task: FakeSession(),
    )
    task = SimpleNamespace(host=SimpleNamespace(platform=platform))

    result = _probe_device(cast(Task, task), "10.0.23.2")

    assert calls["commands"] == expected_commands
    assert calls["read_timeout"] == 20
    assert _ping_is_healthy(str(result.result))


def test_end_to_end_verification_uses_host_traceroute(tmp_path, monkeypatch):
    """Measure endpoint loss and retain generic traceroute evidence."""
    commands = []

    class FakeConnection:
        """Return healthy ping and a generic traceroute path."""

        def send_command(self, command, read_timeout):
            commands.append(command)
            if command.startswith("ping"):
                return "5 packets transmitted, 5 received, 0% packet loss"
            return "2 10.0.12.2\n3 10.0.33.1"

        def disconnect(self):
            """Record an orderly SSH disconnect."""
            commands.append("disconnect")

    monkeypatch.setattr(
        "controller.tools.traffic_engineering.ConnectHandler",
        lambda **kwargs: FakeConnection(),
    )
    tools = TrafficEngineeringTools(FakeNornir(), state_path=tmp_path / "overrides.json")

    result = tools.verify_end_to_end_path("h1a", "10.0.33.31")

    assert result["healthy"] is True
    assert any(command.startswith("sudo -n traceroute") for command in commands)
    assert commands[-1] == "disconnect"