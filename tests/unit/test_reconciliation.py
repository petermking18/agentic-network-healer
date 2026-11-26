from typing import cast
from types import SimpleNamespace
from inspect import signature

from controller.adapters.eos import eos_missing_lines
from controller.adapters.eos import EOSAdapter
from controller.adapters import get_adapter
from controller.adapters.base import DeviceAdapter
from controller.adapters.srlinux import SRLinuxAdapter, srl_missing_lines
from controller.validation.ospf import validate_ospf_cost
from controller.reconciliation.runner import reconcile
from controller.tools.drift import DriftRemediationTools

import pytest
from langchain_core.tools import tool
from nornir.core.task import Task


def test_adapter_registry_rejects_unknown_platform():
    with pytest.raises(ValueError, match="Unsupported network platform"):
        get_adapter("juniper")


def test_adapter_registry_rejects_missing_platform():
    with pytest.raises(ValueError, match="Network platform is not configured"):
        get_adapter(None)


def test_adapter_registry_returns_supported_platforms():
    assert isinstance(get_adapter("eos"), DeviceAdapter)
    assert isinstance(get_adapter("srlinux"), DeviceAdapter)


def test_incomplete_adapter_declares_abstract_methods():
    class IncompleteAdapter(DeviceAdapter):
        pass

    assert "check_config_diff" in IncompleteAdapter.__abstractmethods__
    assert "restore_desired_config" in IncompleteAdapter.__abstractmethods__
    assert "set_ospf_interface_cost" in IncompleteAdapter.__abstractmethods__


class FakeHost:
    data = {
        "ospf_area": "0.0.0.0",
        "interfaces": {"eth2": {"ospf_cost": 10}},
        "deployment": {"enter_commands": ["enter candidate private"]},
    }

    def get(self, key, default=None):
        return self.data.get(key, default)


class FakeTask:
    host = FakeHost()


def test_reconcile_preserves_failed_check_as_error():
    """Keep a failed device read distinct from an in-sync result."""
    class FailedHostResult(list):
        """Represent a failed Nornir host result."""

        failed = True

    class FakeTarget:
        """Return a failed configuration check for the test device."""

        def filter(self, **kwargs):
            """Return the same target for a single-device selection."""
            return self

        def run(self, task):
            """Return a Nornir-shaped failed result."""
            return {"R1": FailedHostResult([SimpleNamespace(result="device timeout")])}

    class FakeNornir:
        """Provide the target used by reconcile."""

        def filter(self, **kwargs):
            """Return the fake target for any inventory filter."""
            return FakeTarget()

    result = reconcile(FakeNornir())[0]

    assert result.drift == ""
    assert result.error == "device timeout"


def test_drift_tools_require_inspect_restore_and_verify(monkeypatch):
    """Require a successful inspection and final clean check around restore."""
    results = iter([
        SimpleNamespace(drift="interface Ethernet2 drift", error=None, restored=False),
        SimpleNamespace(drift="", error=None, restored=True),
        SimpleNamespace(drift="", error=None, restored=False),
    ])
    calls = []

    def fake_reconcile(nr, devices, apply=False):
        """Return staged results and capture mutation mode."""
        calls.append((devices, apply))
        return [next(results)]

    monkeypatch.setattr("controller.tools.drift.reconcile", fake_reconcile)
    nr = SimpleNamespace(inventory=SimpleNamespace(hosts={"R1": object()}))
    tools = DriftRemediationTools(nr)
    tools.begin("R1")

    assert not signature(tools.check_config_diff).parameters
    assert not signature(tools.restore_desired_config).parameters
    assert tool(tools.check_config_diff).args == {}
    assert tool(tools.restore_desired_config).args == {}
    assert tools.restore_desired_config().startswith("ERROR:")
    assert tools.check_config_diff().startswith("Configuration drift detected")
    assert "restored" in tools.restore_desired_config()
    assert not tools.is_complete()
    assert "verification succeeded" in tools.check_config_diff()
    assert tools.is_complete()
    assert calls == [(["R1"], False), (["R1"], True), (["R1"], False)]


def test_drift_tools_reject_unknown_alert_device():
    """Reject an alert whose device is not present in the Nornir inventory."""
    nr = SimpleNamespace(inventory=SimpleNamespace(hosts={"R1": object()}))
    tools = DriftRemediationTools(nr)

    with pytest.raises(ValueError, match="Unknown device"):
        tools.begin("R2")


def test_eos_set_ospf_interface_cost(monkeypatch):
    commands = []

    class FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def send_commands(self, command_list, read_timeout=30):
            commands.extend(command_list)
            return ""

    monkeypatch.setattr("controller.adapters.eos.NetmikoSession", lambda task: FakeSession())
    result = EOSAdapter().set_ospf_interface_cost(cast(Task, FakeTask()), "eth2", 1000)

    assert result.changed is True
    assert commands == [
        "enable",
        "configure terminal",
        "interface Ethernet2",
        "ip ospf cost 1000",
        "end",
    ]


def test_srlinux_set_ospf_interface_cost(monkeypatch):
    commands = []

    class FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def send_commands(self, command_list, read_timeout=30):
            commands.extend(command_list)
            return ""

    monkeypatch.setattr("controller.adapters.srlinux.NetmikoSession", lambda task: FakeSession())
    result = SRLinuxAdapter().set_ospf_interface_cost(cast(Task, FakeTask()), "eth2", 1000)

    assert result.changed is True
    assert commands == [
        "enter candidate private",
        "set / network-instance default protocols ospf instance main area 0.0.0.0 interface ethernet-1/2.0 metric 1000",
        "commit now",
    ]


@pytest.mark.parametrize("interface,cost", [("eth1", 1000), ("eth2", 0), ("eth2", 65536)])
def test_validate_ospf_cost_rejects_unsafe_values(interface, cost):
    with pytest.raises(ValueError):
        validate_ospf_cost(cast(Task, FakeTask()), interface, cost)


def test_eos_missing_lines_finds_missing_cost():
    rendered = """
interface Ethernet2
 no switchport
 ip address 10.0.12.1/30
 ip ospf network point-to-point
 ip ospf cost 10
 no shutdown
exit
"""
    running = """
interface Ethernet2
 no switchport
 ip address 10.0.12.1/30
 ip ospf network point-to-point
 no shutdown
exit
"""

    assert eos_missing_lines(rendered, running) == ["ip ospf cost 10"]


def test_eos_missing_lines_ignores_interface_context():
    rendered = """
lldp run
ip routing
router ospf 1
 router-id 1.1.1.1
 network 10.0.12.0/30 area 0.0.0.0
exit
"""

    assert eos_missing_lines(
        rendered,
        "lldp run\nip routing\nrouter ospf 1\n router-id 1.1.1.1\n network 10.0.12.0/30 area 0.0.0.0",
    ) == []


def test_eos_missing_lines_distinguishes_cost_values():
    rendered = "interface Ethernet2\n ip ospf cost 10\nexit"
    running = "interface Ethernet2\n ip ospf cost 100\n!"

    assert eos_missing_lines(rendered, running) == ["ip ospf cost 10"]


def test_eos_missing_lines_ignores_implicit_switchport_mode():
    assert eos_missing_lines(
        "interface Ethernet1\n switchport mode access\nexit",
        "interface Ethernet1\n switchport access vlan 10",
    ) == []


def test_srl_missing_lines_finds_missing_address_and_cost():
    rendered = """
set / interface ethernet-1/2 subinterface 0 ipv4 address 10.0.23.1/30
set / network-instance default protocols ospf instance main router-id 2.2.2.2
set / network-instance default protocols ospf instance main area 0.0.0.0 interface ethernet-1/2.0 metric 10
"""
    running = """
router-id 2.2.2.2
metric 100
"""

    assert srl_missing_lines(rendered, running) == [
        "set / interface ethernet-1/2 subinterface 0 ipv4 address 10.0.23.1/30",
        "set / network-instance default protocols ospf instance main area 0.0.0.0 interface ethernet-1/2.0 metric 10",
    ]
