"""Read and persist temporary OSPF interface-cost overrides."""

import copy
import json
import os
from pathlib import Path
import tempfile
from typing import Any


DEFAULT_OVERRIDES_PATH = Path("/app/state/ospf-cost-overrides.json")


def load_ospf_overrides(path: str | Path | None = None) -> dict[str, Any]:
    """Load persisted OSPF overrides, returning an empty mapping when absent."""
    override_path = Path(path or os.getenv("OSPF_OVERRIDES_FILE", DEFAULT_OVERRIDES_PATH))
    try:
        value = json.loads(override_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(value, dict):
        raise ValueError("OSPF override state must be a JSON object")
    return value


def save_ospf_overrides(overrides: dict[str, Any], path: str | Path | None = None) -> None:
    """Atomically persist the current OSPF override mapping."""
    override_path = Path(path or os.getenv("OSPF_OVERRIDES_FILE", DEFAULT_OVERRIDES_PATH))
    override_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=override_path.parent,
            delete=False,
        ) as state_file:
            json.dump(overrides, state_file, indent=2, sort_keys=True)
            state_file.write("\n")
            temporary_path = state_file.name
        os.replace(temporary_path, override_path)
    finally:
        if temporary_path and os.path.exists(temporary_path):
            os.unlink(temporary_path)


def resolve_host_data(
    device: str,
    host_data: dict[str, Any],
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return copied host data with temporary OSPF costs applied."""
    resolved = copy.deepcopy(host_data)
    device_overrides = (overrides or {}).get(device, {})
    for interface, override in device_overrides.items():
        if interface not in resolved.get("interfaces", {}):
            continue
        status = override.get("status")
        cost_key = "baseline_cost" if status == "pending_clear" else "cost"
        if cost_key in override:
            resolved["interfaces"][interface]["ospf_cost"] = override[cost_key]
    return resolved


def transitioning_ospf_interfaces(
    overrides: dict[str, Any],
    device: str,
) -> set[str]:
    """Return interfaces whose OSPF cost is in a guarded apply or clear transition."""
    return {
        interface
        for interface, override in overrides.get(device, {}).items()
        if override.get("status") in {"pending_apply", "pending_clear"}
    }