import re

from nornir.core.task import Result, Task

from controller.adapters.base import DeviceAdapter
from controller.transports.netmiko import NetmikoSession
from shared.ospf_overrides import load_ospf_overrides, transitioning_ospf_interfaces


def srl_missing_lines(
    rendered: str,
    running_config: str,
    ignore_ospf_cost_interfaces: set[str] | None = None,
) -> list[str]:
    """Find desired SR Linux commands missing from running configuration."""
    running = running_config.lower()
    missing: list[str] = []

    for line in rendered.splitlines():
        normalized = " ".join(line.strip().lower().split())
        if not normalized.startswith("set /"):
            continue

        if " ipv4 address " in normalized:
            address = normalized.rsplit("address ", 1)[-1]
            if address not in running:
                missing.append(normalized)
        elif " metric " in normalized:
            interface_match = re.search(r" interface ethernet-1/(\d+)\.0 metric ", normalized)
            if (
                interface_match
                and f"eth{interface_match.group(1)}" in (ignore_ospf_cost_interfaces or set())
            ):
                continue
            if not _has_srl_ospf_metric(running_config, normalized):
                missing.append(normalized)
        elif " router-id " in normalized:
            router_id = normalized.rsplit("router-id ", 1)[-1]
            if f"router-id {router_id}" not in running:
                missing.append(normalized)

    return missing


def _has_srl_ospf_metric(running_config: str, desired_line: str) -> bool:
    """Check an OSPF metric under its desired interface in hierarchical config."""
    match = re.fullmatch(
        r"set / network-instance (\S+) protocols ospf instance (\S+) "
        r"area (\S+) interface (\S+) metric (\S+)",
        desired_line,
    )
    if not match:
        return False

    network_instance, instance, area, interface, metric = match.groups()
    desired_path = [
        f"network-instance {network_instance}",
        "protocols",
        "ospf",
        f"instance {instance}",
        f"area {area}",
        f"interface {interface}",
    ]
    stack: list[str] = []

    for raw_line in running_config.splitlines():
        line = " ".join(raw_line.strip().lower().split())
        if line.endswith("{"):
            stack.append(line[:-1].strip())
        elif line == "}":
            if stack:
                stack.pop()
        elif line == f"metric {metric}" and stack[-len(desired_path):] == desired_path:
            return True

    return False


class SRLinuxAdapter(DeviceAdapter):
    """Execute reconciliation commands on Nokia SR Linux devices."""

    def check_config_diff(
        self,
        task: Task,
        rendered: str,
        overrides: dict | None = None,
    ) -> Result:
        """Compare rendered configuration with SR Linux running state."""
        try:
            deployment = task.host.get("deployment")
            with NetmikoSession(task) as session:
                running_config = session.send_commands([
                    "environment cli-engine type advanced",
                    "info from running",
                ], deployment.get("read_timeout", 15))
            transitions = transitioning_ospf_interfaces(
                    load_ospf_overrides() if overrides is None else overrides,
                    task.host.name,
            )
            missing = srl_missing_lines(rendered, running_config, transitions)
            diff = "\n".join(f"- {line}" for line in missing)
            return Result(host=task.host, result=diff, changed=bool(diff))
        except Exception as error:
            return Result(host=task.host, result=f"{type(error).__name__}: {error}", failed=True)

    def restore_desired_config(self, task: Task, rendered: str) -> Result:
        """Apply rendered configuration commands to SR Linux."""
        config_commands = [line for line in rendered.splitlines() if line.strip()]

        try:
            deployment = task.host.get("deployment")
            with NetmikoSession(task) as session:
                output = session.send_commands([
                    *deployment["enter_commands"],
                    *config_commands,
                    "commit now",
                ], deployment.get("read_timeout", 15))
        except Exception as error:
            return Result(host=task.host, result=f"{type(error).__name__}: {error}", failed=True)

        error_patterns = task.host.get("deployment", {}).get("error_patterns", [])
        if any(pattern in output.lower() for pattern in error_patterns):
            return Result(host=task.host, result=output, failed=True)

        return Result(host=task.host, result=output, changed=True)

    def set_ospf_interface_cost(self, task: Task, interface: str, cost: int) -> Result:
        """Set an SR Linux interface OSPF cost."""
        try:
            physical_interface = f"ethernet-1/{interface[3:]}.0"
            deployment = task.host.get("deployment")
            with NetmikoSession(task) as session:
                output = session.send_commands([
                    *deployment["enter_commands"],
                    "set / network-instance default protocols ospf instance main "
                    f"area {task.host.data['ospf_area']} interface {physical_interface} metric {cost}",
                    "commit now",
                ], deployment.get("read_timeout", 15))
        except Exception as error:
            return Result(host=task.host, result=f"{type(error).__name__}: {error}", failed=True)

        error_patterns = task.host.get("deployment", {}).get("error_patterns", [])
        if any(pattern in output.lower() for pattern in error_patterns):
            return Result(host=task.host, result=output, failed=True)

        return Result(host=task.host, result=output, changed=True)
