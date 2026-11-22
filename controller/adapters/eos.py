from nornir.core.task import Result, Task

from controller.adapters.base import DeviceAdapter
from controller.transports.netmiko import NetmikoSession


def interface_blocks(config: str) -> dict[str, set[str]]:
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


def eos_missing_lines(rendered: str, running_config: str) -> list[str]:
    ignored = {"lldp run", "ip routing", "exit", "switchport mode access", "no shutdown"}
    desired_interface_blocks = interface_blocks(rendered)
    running_interface_blocks = interface_blocks(running_config)
    missing: list[str] = []

    for interface, desired_lines in desired_interface_blocks.items():
        running_lines = running_interface_blocks.get(interface, set())
        for line in desired_lines:
            if line not in ignored and line not in running_lines:
                missing.append(line)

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
    def check_config_diff(self, task: Task, rendered: str) -> Result:
        try:
            with NetmikoSession(task) as session:
                running_config = session.send_commands(["enable", "show running-config"])
            missing = eos_missing_lines(rendered, running_config)
            diff = "\n".join(f"- {line}" for line in missing)
            return Result(host=task.host, result=diff, changed=bool(diff))
        except Exception as error:
            return Result(host=task.host, result=f"{type(error).__name__}: {error}", failed=True)

    def restore_desired_config(self, task: Task, rendered: str) -> Result:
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
