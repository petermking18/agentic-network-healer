"""Read device configuration and publishable drift observations."""

from datetime import datetime, timezone
import os
from pathlib import Path
import re
from types import SimpleNamespace
from typing import Any

from jinja2 import Environment, FileSystemLoader, StrictUndefined
from nornir import InitNornir
from nornir.core import Nornir
from nornir.core.task import Result, Task
from shared.ospf_overrides import (
    load_ospf_overrides,
    resolve_host_data,
    transitioning_ospf_interfaces,
)


def _default_network_dir() -> Path:
    """Find the repository or mounted container network configuration directory."""
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "network"
        if candidate.is_dir():
            return candidate
    return Path("/app/network")


DEFAULT_NETWORK_DIR = _default_network_dir()


def create_nornir(
    network_dir: str | Path | None = None,
    workers: int = 10,
) -> Nornir:
    """Create an independent Nornir instance using the shared network inventory."""
    directory = Path(network_dir or os.getenv("NETWORK_DIR", DEFAULT_NETWORK_DIR))
    return InitNornir(
        config_file=str(directory / "config.yaml"),
        inventory={
            "plugin": "SimpleInventory",
            "options": {
                "host_file": str(directory / "inventory" / "hosts.yaml"),
                "group_file": str(directory / "inventory" / "groups.yaml"),
            },
        },
        logging={"enabled": False},
        runner={"plugin": "threaded", "options": {"num_workers": workers}},
    )


def render_desired(
    task: Task,
    overrides: dict[str, Any] | None = None,
) -> str:
    """Render the intended configuration for one inventoried device."""
    network_dir = Path(os.getenv("NETWORK_DIR", DEFAULT_NETWORK_DIR))
    template_prefix = task.host.get("template_prefix")
    template_name = f"{template_prefix}-{task.host.data['role']}.j2"
    resolved_overrides = load_ospf_overrides() if overrides is None else overrides
    render_host = SimpleNamespace(
        data=resolve_host_data(
            task.host.name,
            task.host.data,
            resolved_overrides,
        )
    )
    environment = Environment(
        loader=FileSystemLoader(str(network_dir / "templates")),
        undefined=StrictUndefined,
        keep_trailing_newline=True,
    )
    return environment.get_template(template_name).render(host=render_host)


def _send_commands(task: Task, commands: list[str], read_timeout: int = 30) -> str:
    """Run read-only CLI commands through the task's configured Netmiko connection."""
    connection = task.host.get_connection("netmiko", task.nornir.config)
    try:
        return "\n".join(
            connection.send_command_timing(
                command,
                cmd_verify=False,
                read_timeout=read_timeout,
            )
            for command in commands
        )
    finally:
        task.host.close_connection("netmiko")


def _eos_interface_blocks(config: str) -> dict[str, set[str]]:
    """Group EOS configuration lines by their interface stanza."""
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


def _eos_missing_lines(
    rendered: str,
    running_config: str,
    ignore_ospf_cost_interfaces: set[str] | None = None,
) -> list[str]:
    """Return desired EOS lines missing from the running configuration."""
    ignored = {"lldp run", "ip routing", "exit", "switchport mode access", "no shutdown"}
    desired_blocks = _eos_interface_blocks(rendered)
    running_blocks = _eos_interface_blocks(running_config)
    missing: list[str] = []

    for interface, desired_lines in desired_blocks.items():
        running_lines = running_blocks.get(interface, set())
        logical_interface = f"eth{interface.rsplit('ethernet', 1)[-1]}"
        missing.extend(
            f"{interface}: {line}" for line in desired_lines
            if line not in ignored
            and line not in running_lines
            and not (
                logical_interface in (ignore_ospf_cost_interfaces or set())
                and line.startswith("ip ospf cost ")
            )
        )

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
        if normalized.startswith(("network ", "router-id ")) and normalized not in running_flat:
            missing.append(normalized)
    return missing


def _srl_has_ospf_metric(running_config: str, desired_line: str) -> bool:
    """Check a desired OSPF metric under its hierarchical SR Linux interface."""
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


def _srl_missing_lines(
    rendered: str,
    running_config: str,
    ignore_ospf_cost_interfaces: set[str] | None = None,
) -> list[str]:
    """Return desired SR Linux commands missing from the running configuration."""
    running = running_config.lower()
    missing: list[str] = []
    for raw_line in rendered.splitlines():
        normalized = " ".join(raw_line.strip().lower().split())
        if not normalized.startswith("set /"):
            continue
        if " ipv4 address " in normalized:
            if normalized.rsplit("address ", 1)[-1] not in running:
                missing.append(normalized)
        elif " metric " in normalized:
            interface_match = re.search(r" interface ethernet-1/(\d+)\.0 metric ", normalized)
            if (
                interface_match
                and f"eth{interface_match.group(1)}" in (ignore_ospf_cost_interfaces or set())
            ):
                continue
            if not _srl_has_ospf_metric(running_config, normalized):
                missing.append(normalized)
        elif " router-id " in normalized:
            router_id = normalized.rsplit("router-id ", 1)[-1]
            if f"router-id {router_id}" not in running:
                missing.append(normalized)
    return missing


def check_config_diff(task: Task) -> Result:
    """Compare one device's running state with the rendered desired state."""
    overrides = load_ospf_overrides()
    rendered = render_desired(task, overrides)
    transitions = transitioning_ospf_interfaces(overrides, task.host.name)
    deployment: dict[str, Any] = task.host.get("deployment", {})
    try:
        if task.host.platform == "eos":
            running = _send_commands(task, ["enable", "show running-config"])
            missing = _eos_missing_lines(rendered, running, transitions)
        elif task.host.platform == "srlinux":
            running = _send_commands(
                task,
                ["environment cli-engine type advanced", "info from running"],
                deployment.get("read_timeout", 15),
            )
            missing = _srl_missing_lines(rendered, running, transitions)
        else:
            raise ValueError(f"Unsupported network platform: {task.host.platform}")
        diff = "\n".join(f"- {line}" for line in missing)
        return Result(host=task.host, result=diff, changed=bool(diff))
    except Exception as error:
        return Result(
            host=task.host,
            result=f"{type(error).__name__}: {error}",
            failed=True,
        )


def build_config_event(
    device: str,
    status: str,
    config_drift: str = "",
    error: str | None = None,
    observed_at: str | None = None,
) -> dict[str, str]:
    """Create a timestamped drift, in-sync, or check-error event."""
    if status not in {"drift", "in_sync", "error"}:
        raise ValueError(f"Unsupported configuration status: {status}")
    event = {
        "source": "config-collector",
        "device": device,
        "status": status,
        "observed_at": observed_at or datetime.now(timezone.utc).isoformat(),
    }
    if status == "drift":
        event["config_drift"] = config_drift
    if status == "error" and error is not None:
        event["error"] = error
    return event


def collect_config_events(
    nr: Nornir,
    devices: list[str] | None = None,
) -> list[dict[str, str]]:
    """Poll selected routers and return one status event per router."""
    target = nr.filter(filter_func=lambda host: host.data.get("role") == "router")
    if devices is not None:
        target = target.filter(filter_func=lambda host: host.name in devices)
    results = target.run(task=check_config_diff, on_good=True, on_failed=True)

    events: list[dict[str, str]] = []
    observed_at = datetime.now(timezone.utc).isoformat()
    for device, host_result in results.items():
        result = host_result[-1]
        output = str(result.result)
        if getattr(host_result, "failed", False) or result.failed:
            events.append(build_config_event(device, "error", error=output, observed_at=observed_at))
        elif output:
            events.append(build_config_event(device, "drift", output, observed_at=observed_at))
        else:
            events.append(build_config_event(device, "in_sync", observed_at=observed_at))
    return events