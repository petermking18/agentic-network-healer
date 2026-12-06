"""Inventory-backed tools for agent-led OSPF traffic engineering."""

import ipaddress
import json
import os
import re

import yaml
from netmiko import ConnectHandler
from nornir.core.task import Result, Task

from controller.nornir import NETWORK_DIR
from controller.reconciliation.runner import set_ospf_interface_cost as set_cost_task
from controller.transports.netmiko import NetmikoSession
from shared.ospf_overrides import load_ospf_overrides, save_ospf_overrides


PING_COUNT = 5
PING_IDENTIFIER = 4243


def _ping_is_healthy(output: str) -> bool:
    """Return whether a device ping summary reports at least 95% success."""
    match = re.search(r"(\d+(?:\.\d+)?)%\s*packet\s*loss", output, re.IGNORECASE)
    if match:
        return float(match.group(1)) <= 5.0
    match = re.search(r"success rate is (\d+) percent", output, re.IGNORECASE)
    if match:
        return int(match.group(1)) >= 95
    match = re.search(r"\((\d+)\s*/\s*(\d+)\)", output)
    return bool(match and int(match.group(2)) > 0 and int(match.group(1)) / int(match.group(2)) >= 0.95)


def _probe_device(task: Task, target_ip: str) -> Result:
    """Ping a directly connected peer using the device's native CLI syntax."""
    commands = (
        [
            "environment cli-engine type advanced",
            f"ping {target_ip} -c {PING_COUNT} network-instance default",
        ]
        if task.host.platform == "srlinux"
        else ["enable", f"ping {target_ip} repeat {PING_COUNT}"]
    )
    try:
        with NetmikoSession(task) as session:
            output = session.send_commands(commands, read_timeout=20)
    except Exception as error:
        return Result(host=task.host, result=f"{type(error).__name__}: {error}", failed=True)
    return Result(host=task.host, result=output)


class TrafficEngineeringTools:
    """Expose generic link, OSPF-cost, and endpoint verification tools."""

    def __init__(self, nr, state_path=None) -> None:
        """Bind traffic tools to the active inventory and shared override state."""
        self.nr = nr
        self.state_path = state_path
        with (NETWORK_DIR / "endpoints.yaml").open(encoding="utf-8") as endpoints_file:
            self.endpoints = yaml.safe_load(endpoints_file)["hosts"]
        self._signal = None

    def begin(self, signal) -> None:
        """Validate and retain the endpoint scope for one probe incident."""
        if signal.source != "probe":
            raise ValueError("Traffic engineering requires a probe alert")
        if signal.source_host not in self.endpoints or signal.target_host not in self.endpoints:
            raise ValueError("Probe endpoints are not present in network/endpoints.yaml")
        if self.endpoints[signal.target_host]["ipv4"] != signal.target_ip:
            raise ValueError("Probe target IP does not match the endpoint inventory")
        self._signal = signal

    def inspect_links(self) -> str:
        """Probe every inventoried router link and report its peer and OSPF cost."""
        overrides = self._load_overrides()
        observations = []
        for device, host in self.nr.inventory.hosts.items():
            for interface, data in host.data.get("interfaces", {}).items():
                if "ospf_cost" not in data:
                    continue
                peer = self._find_peer(device, data.get("network"))
                if peer is None:
                    continue
                peer_device, peer_interface, peer_ip = peer
                observation = self._probe_peer(device, interface, peer_ip)
                override = overrides.get(device, {}).get(interface, {})
                observations.append({
                    **observation,
                    "peer_device": peer_device,
                    "peer_interface": peer_interface,
                    "baseline_cost": data["ospf_cost"],
                    "cost": data["ospf_cost"] if override.get("status") == "pending_clear" else override.get("cost", data["ospf_cost"]),
                    "override_status": override.get("status"),
                })
        return json.dumps({"links": observations}, sort_keys=True)

    def set_ospf_interface_cost(self, device: str, interface: str, cost: int) -> str:
        """Apply one inventory-validated OSPF cost and track it as desired state."""
        host = self.nr.inventory.hosts.get(device)
        interfaces = host.data.get("interfaces", {}) if host else {}
        interface_data = interfaces.get(interface, {})
        baseline_cost = interface_data.get("ospf_cost")
        if baseline_cost is None:
            return f"ERROR: {device} {interface} is not an inventoried OSPF interface."
        if isinstance(cost, bool) or not isinstance(cost, int) or not 1 <= cost <= 65535:
            return "ERROR: OSPF cost must be an integer between 1 and 65535."

        result = self.nr.filter(name=device).run(
            task=set_cost_task,
            interface=interface,
            cost=cost,
            on_good=True,
            on_failed=True,
        ).get(device)
        if not result or result.failed or result[-1].failed:
            detail = str(result[-1].result) if result else "no device result"
            return f"ERROR: Failed to set {device} {interface} OSPF cost: {detail}"

        overrides = self._load_overrides()
        if cost == baseline_cost:
            entry = None
            self._store_override(overrides, device, interface, entry)
        else:
            entry = {
                "interface": interface,
                "baseline_cost": baseline_cost,
                "cost": cost,
                "status": "pending_apply",
            }
            if self._signal is not None:
                entry.update({
                    "source_host": self._signal.source_host,
                    "target_host": self._signal.target_host,
                    "target_ip": self._signal.target_ip,
                })
            self._store_override(overrides, device, interface, entry)

        if cost == baseline_cost:
            return f"Set {device} {interface} to baseline cost {baseline_cost}; verify end-to-end traffic."
        return f"Set {device} {interface} OSPF cost to {cost}; verify end-to-end traffic."

    def verify_end_to_end_path(self, source_host: str, target_ip: str) -> dict[str, object]:
        """Measure endpoint packet loss and return traceroute evidence."""
        if source_host not in self.endpoints:
            return {"healthy": False, "error": f"Unknown source endpoint: {source_host}"}
        try:
            target_ip = str(ipaddress.ip_address(target_ip))
        except ValueError:
            return {"healthy": False, "error": "Target must be a valid IP address."}
        if target_ip not in {endpoint["ipv4"] for endpoint in self.endpoints.values()}:
            return {"healthy": False, "error": "Target IP is not present in the endpoint inventory."}

        try:
            connection = ConnectHandler(
                device_type="linux",
                host=f"clab-network-{source_host}",
                username=os.getenv("LAB_HOST_USERNAME", "admin"),
                password=os.getenv("LAB_HOST_PASSWORD", "admin"),
            )
            try:
                ping_output = connection.send_command(
                    f"ping -e {PING_IDENTIFIER} -c {PING_COUNT} -W 2 {target_ip}",
                    read_timeout=PING_COUNT * 2 + 5,
                )
                trace_output = connection.send_command(
                    f"sudo -n traceroute -n -m 8 -w 1 {target_ip}",
                    read_timeout=15,
                )
            finally:
                connection.disconnect()
        except Exception as error:
            return {"healthy": False, "error": f"{type(error).__name__}: {error}"}

        loss_match = re.search(r"([\d.]+)%\s*packet\s*loss", str(ping_output), re.IGNORECASE)
        loss = float(loss_match.group(1)) if loss_match else 100.0
        healthy = loss <= 5.0
        if healthy:
            self._activate_pending_overrides()
        return {
            "healthy": healthy,
            "packet_loss_pct": loss,
            "traceroute": str(trace_output)[-1000:],
        }

    def has_overrides(self) -> bool:
        """Return whether any runtime OSPF cost override is stored."""
        return any(self._load_overrides().values())

    def _find_peer(self, device: str, network: str | None):
        """Find the other inventoried router interface on the same subnet."""
        if not network:
            return None
        for peer_device, host in self.nr.inventory.hosts.items():
            if peer_device == device:
                continue
            for peer_interface, data in host.data.get("interfaces", {}).items():
                if data.get("network") == network and data.get("ip"):
                    return peer_device, peer_interface, data["ip"].split("/", 1)[0]
        return None

    def _probe_peer(self, device: str, interface: str, target_ip: str) -> dict[str, object]:
        """Run and normalize one direct peer probe through Nornir."""
        result = self.nr.filter(name=device).run(
            task=_probe_device,
            target_ip=target_ip,
            on_good=True,
            on_failed=True,
        ).get(device)
        if not result or result.failed or result[-1].failed:
            detail = str(result[-1].result) if result else "no device result"
            return {
                "device": device,
                "interface": interface,
                "target": target_ip,
                "healthy": False,
                "detail": detail,
            }
        output = str(result[-1].result)
        return {
            "device": device,
            "interface": interface,
            "target": target_ip,
            "healthy": _ping_is_healthy(output),
            "detail": output[-300:],
        }

    def _store_override(self, overrides, device: str, interface: str, entry) -> None:
        """Persist or remove one interface override without changing other entries."""
        updated = dict(overrides)
        device_entries = dict(updated.get(device, {}))
        if entry is None:
            device_entries.pop(interface, None)
        else:
            device_entries[interface] = entry
        if device_entries:
            updated[device] = device_entries
        else:
            updated.pop(device, None)
        save_ospf_overrides(updated, self.state_path)

    def _activate_pending_overrides(self) -> None:
        """Finalize pending OSPF changes after healthy end-to-end verification."""
        overrides = self._load_overrides()
        changed = False
        for device, device_entries in list(overrides.items()):
            for interface, entry in list(device_entries.items()):
                if entry.get("status") == "pending_apply":
                    if self._signal is not None:
                        incident_matches = (
                            entry.get("source_host") == self._signal.source_host
                            and entry.get("target_ip") == self._signal.target_ip
                        )
                        if not incident_matches:
                            continue
                    entry["status"] = "active"
                    changed = True
                elif entry.get("status") == "pending_clear":
                    device_entries.pop(interface)
                    changed = True
            if not device_entries:
                overrides.pop(device)
        if changed:
            save_ospf_overrides(overrides, self.state_path)

    def _load_overrides(self):
        """Load persisted override state from the configured shared file."""
        return load_ospf_overrides(self.state_path)