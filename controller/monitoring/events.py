"""Normalize telemetry events into gatekeeper health signals."""

import json
from typing import Any

from controller.monitoring.gatekeeper import HealthSignal


def normalize_probe_event(payload: Any) -> HealthSignal:
    """Convert a normalized probe payload into a health signal."""
    event = _load_payload(payload)
    source_host = event.get("source_host") or event.get("source")
    target_ip = event.get("target_ip") or event.get("target")
    device = event.get("device") or map_probe_scope(
        str(source_host or "unknown"), str(target_ip or "")
    )[0]
    interface = event.get("interface") or target_ip
    return HealthSignal(
        source="probe",
        device=device,
        interface=str(interface) if interface is not None else None,
        packet_loss_pct=_optional_float(event.get("packet_loss_pct")),
        rtt_ms=_optional_float(event.get("rtt_ms")),
        source_host=str(source_host) if source_host is not None else None,
        source_ip=(
            str(event["source_ip"]) if event.get("source_ip") is not None else None
        ),
        target_host=(
            str(event["target_host"]) if event.get("target_host") is not None else None
        ),
        target_ip=str(target_ip) if target_ip is not None else None,
    )


def normalize_interface_event(payload: Any) -> HealthSignal:
    """Convert a gNMI interface payload into a health signal."""
    event = _load_payload(payload)
    device = str(event.get("device") or event.get("target") or event.get("source") or "unknown")
    interface = event.get("interface") or event.get("name") or event.get("path")

    oper_status = str(event.get("oper_status") or event.get("oper-state") or "").lower()
    packet_loss = event.get("packet_loss_pct")
    rtt_ms = event.get("rtt_ms")

    if packet_loss is None:
        if event.get("discards") is not None or event.get("errors") is not None:
            discards = _optional_float(event.get("discards")) or 0.0
            errors = _optional_float(event.get("errors")) or 0.0
            packet_loss = discards + errors
    if oper_status in {"down", "not-present", "unknown"}:
        packet_loss = 100.0

    return HealthSignal(
        source="telemetry.interface",
        device=device,
        interface=str(interface) if interface is not None else None,
        packet_loss_pct=_optional_float(packet_loss),
        rtt_ms=_optional_float(rtt_ms),
    )


def normalize_config_event(payload: Any) -> HealthSignal | None:
    """Convert a config status event into a drift or recovery signal."""
    event = _load_payload(payload)
    status = event.get("status")
    if status == "error":
        return None
    if status not in {"drift", "in_sync"}:
        raise ValueError(f"Unsupported configuration status: {status}")
    device = event.get("device")
    if not isinstance(device, str) or not device:
        raise ValueError("Config status event must include a device name")
    drift = event.get("config_drift") if status == "drift" else None
    if status == "drift" and not isinstance(drift, str):
        raise ValueError("Drift event must include a config_drift string")
    return HealthSignal(
        source="reconciliation",
        device=device,
        config_drift=drift or None,
    )


def map_probe_scope(source: str, target: str) -> tuple[str, str | None]:
    """Map a topology host probe to its source edge and target IP scope."""
    if source in {"h1a", "h1b"}:
        return "R1", str(target)
    if source in {"h3a", "h3b"}:
        return "R3", str(target)
    return str(source), str(target)


def format_probe_endpoint(host: str | None, address: str | None) -> str:
    """Format one probe endpoint using its event-provided hostname and IP."""
    if host and address:
        return f"{host} ({address})"
    if host:
        return host
    return address or "unknown"


def _load_payload(payload: Any) -> dict[str, Any]:
    if isinstance(payload, dict):
        return payload
    if isinstance(payload, bytes):
        payload = payload.decode("utf-8")
    if isinstance(payload, str):
        value = json.loads(payload)
        if not isinstance(value, dict):
            raise ValueError("Telemetry payload must be a JSON object")
        return value
    raise TypeError("Telemetry payload must be a mapping or JSON string")


def _optional_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
