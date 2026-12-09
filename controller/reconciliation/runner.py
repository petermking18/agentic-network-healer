from dataclasses import dataclass
from types import SimpleNamespace
import time
from typing import Any

from jinja2 import Environment, FileSystemLoader, StrictUndefined
from nornir.core.task import Result, Task

from controller.adapters import get_adapter
from controller.nornir import NETWORK_DIR
from controller.validation.ospf import validate_ospf_cost
from shared.ospf_overrides import load_ospf_overrides, resolve_host_data


TEMPLATES_DIR = NETWORK_DIR / "templates"


@dataclass(frozen=True)
class ReconciliationResult:
    """Record the outcome of reconciling one device."""

    device: str
    drift: str
    restored: bool
    output: str
    error: str | None = None


def render_desired(
    task: Task,
    overrides: dict[str, Any] | None = None,
) -> Result:
    """Render the desired configuration for a device."""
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
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        undefined=StrictUndefined,
        keep_trailing_newline=True,
    )
    rendered = environment.get_template(template_name).render(host=render_host)
    return Result(host=task.host, result=rendered, changed=False)


def check_config_diff(task: Task) -> Result:
    """Check one device for configuration drift."""
    overrides = load_ospf_overrides()
    rendered = str(render_desired(task, overrides).result)

    try:
        adapter = get_adapter(task.host.platform)
        return adapter.check_config_diff(task, rendered, overrides)
    except Exception as error:
        return Result(host=task.host, result=f"{type(error).__name__}: {error}", failed=True)


def restore_desired_config(task: Task) -> Result:
    """Restore one device to its rendered desired configuration."""
    rendered = str(render_desired(task).result)

    try:
        adapter = get_adapter(task.host.platform)
        return adapter.restore_desired_config(task, rendered)
    except Exception as error:
        return Result(host=task.host, result=f"{type(error).__name__}: {error}", failed=True)


def set_ospf_interface_cost(task: Task, interface: str, cost: int) -> Result:
    """Validate and set one interface OSPF cost."""
    try:
        validate_ospf_cost(task, interface, cost)
        adapter = get_adapter(task.host.platform)
        return adapter.set_ospf_interface_cost(task, interface, cost)
    except Exception as error:
        return Result(host=task.host, result=f"{type(error).__name__}: {error}", failed=True)


def _last_result(host_result) -> str:
    """Return the latest result value from a Nornir host result."""
    return str(host_result[-1].result)


def _run_including_failed(target, task):
    """Run a task for selected hosts, retrying and recovering failed hosts."""
    results = target.run(task=task, on_good=True, on_failed=True)
    for host_name, host_result in results.items():
        if not host_result.failed:
            target.data.recover_host(host_name)
    return results


def reconcile(
    nr,
    devices: list[str] | None = None,
    apply: bool = False,
    verify_attempts: int = 5,
    verify_delay: float = 0.5,
) -> list[ReconciliationResult]:
    """Check selected devices and optionally restore detected drift."""
    target = nr.filter(filter_func=lambda host: devices is None or host.name in devices)
    checked = _run_including_failed(target, check_config_diff)

    results: list[ReconciliationResult] = []
    for host_name, host_result in checked.items():
        initial_output = _last_result(host_result)
        error = initial_output if host_result.failed else None
        diff = "" if error else initial_output
        restored = False

        if apply and diff:
            restored_result = _run_including_failed(
                target.filter(name=host_name), restore_desired_config
            )
            host_restored = restored_result[host_name]
            restored = not host_restored.failed
            if host_restored.failed:
                error = _last_result(host_restored)

            if restored:
                for _ in range(verify_attempts):
                    time.sleep(verify_delay)
                    verify = _run_including_failed(
                        target.filter(name=host_name), check_config_diff
                    )
                    verify_result = verify[host_name]
                    verify_output = _last_result(verify_result)
                    if verify_result.failed:
                        error = verify_output
                        diff = ""
                        break
                    if not verify_output:
                        diff = ""
                        break
                    diff = verify_output

        results.append(ReconciliationResult(
            device=host_name,
            drift=diff,
            restored=restored,
            output=initial_output,
            error=error,
        ))

    return results
