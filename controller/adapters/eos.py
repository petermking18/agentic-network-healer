from nornir.core.task import Result, Task

from controller.adapters.base import DeviceAdapter
from controller.transports.netmiko import NetmikoSession
from shared.ospf_overrides import load_ospf_overrides, transitioning_ospf_interfaces


def interface_blocks(config: str) -> dict[str, set[str]]:
    """Group EOS configuration lines by interface."""
    blocks: dict[str, set[str]] = {}
    current: str | None = None

    for raw_line in config.splitlines():
        line = " ".join(raw_line.strip().lower().split())
        if line.startswith("interface "):
            current = line
            blocks.setdefault(current, set())
        elif current and (line in {"!", "exit"} or not line):
            current = None
        elif current:
            blocks[current].add(line)

    return blocks


def eos_missing_lines(
    rendered: str,
    running_config: str,
    ignore_ospf_cost_interfaces: set[str] | None = None,
) -> list[str]:
    """Find desired EOS lines missing from running configuration."""
    ignored = {"lldp run", "ip routing", "exit", "switchport mode access", "no shutdown"}
    desired_interface_blocks = interface_blocks(rendered)
    running_interface_blocks = interface_blocks(running_config)
    missing: list[str] = []

    for interface, desired_lines in desired_interface_blocks.items():
        running_lines = running_interface_blocks.get(interface, set())
        logical_interface = f"eth{interface.rsplit('ethernet', 1)[-1]}"
        for line in desired_lines:
            if (
                logical_interface in (ignore_ospf_cost_interfaces or set())
                and line.startswith("ip ospf cost ")
            ):
                continue
            if line not in ignored and line not in running_lines:
                missing.append(f"{interface}: {line}")

    running_flat = {
        " ".join(line.lower().split())
        for line in running_config.splitlines()
        if line.strip()
    }
    for raw_line in rendered.splitlines():
        normalized = " ".join(raw_line.strip().lower().split())
        if not normalized or normalized in ignored:
            continue
        if normalized.startswith("interface ") or normalized.startswith("router ospf"):
            continue
        if normalized.startswith("network ") or normalized.startswith("router-id "):
            if normalized not in running_flat:
                missing.append(normalized)

    return missing


class EOSAdapter(DeviceAdapter):
    """Execute reconciliation commands on Arista EOS devices."""

    def check_config_diff(
        self,
        task: Task,
        rendered: str,
        overrides: dict | None = None,
    ) -> Result:
        """Compare rendered configuration with EOS running state."""
        try:
            with NetmikoSession(task) as session:
                running_config = session.send_commands(["enable", "show running-config"])
            transitions = transitioning_ospf_interfaces(
                load_ospf_overrides() if overrides is None else overrides,
                task.host.name,
            )
            missing = eos_missing_lines(rendered, running_config, transitions)
            diff = "\n".join(f"- {line}" for line in missing)
            return Result(host=task.host, result=diff, changed=bool(diff))
        except Exception as error:
            return Result(host=task.host, result=f"{type(error).__name__}: {error}", failed=True)

    def restore_desired_config(self, task: Task, rendered: str) -> Result:
        """Apply rendered configuration commands to EOS."""
        config_commands = [line for line in rendered.splitlines() if line.strip()]

        try:
            with NetmikoSession(task) as session:
                output = session.send_commands([
                    "enable",
                    "configure terminal",
                    *config_commands,
                    "end",
                ])
        except Exception as error:
            return Result(host=task.host, result=f"{type(error).__name__}: {error}", failed=True)

        error_patterns = task.host.get("deployment", {}).get("error_patterns", [])
        if any(pattern in output.lower() for pattern in error_patterns):
            return Result(host=task.host, result=output, failed=True)

        return Result(host=task.host, result=output, changed=True)

    def set_ospf_interface_cost(self, task: Task, interface: str, cost: int) -> Result:
        """Set an EOS interface OSPF cost."""
        try:
            physical_interface = f"Ethernet{interface[3:]}"
            with NetmikoSession(task) as session:
                output = session.send_commands([
                    "enable",
                    "configure terminal",
                    f"interface {physical_interface}",
                    f"ip ospf cost {cost}",
                    "end",
                ])
        except Exception as error:
            return Result(host=task.host, result=f"{type(error).__name__}: {error}", failed=True)

        error_patterns = task.host.get("deployment", {}).get("error_patterns", [])
        if any(pattern in output.lower() for pattern in error_patterns):
            return Result(host=task.host, result=output, failed=True)

        return Result(host=task.host, result=output, changed=True)
