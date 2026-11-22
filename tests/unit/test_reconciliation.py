from controller.adapters.eos import eos_missing_lines
from controller.adapters import get_adapter
from controller.adapters.base import DeviceAdapter
from controller.adapters.srlinux import srl_missing_lines

import pytest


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
