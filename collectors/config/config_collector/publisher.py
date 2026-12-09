"""Poll device configuration and publish status events to NATS."""

import asyncio
import json
import logging
import os

import nats

from .poller import collect_config_events, create_nornir


logger = logging.getLogger(__name__)


def confirm_config_drift(
    events: list[dict[str, str]],
    pending_drift: dict[str, str],
) -> list[dict[str, str]]:
    """Publish drift only after the same difference appears in consecutive polls."""
    confirmed: list[dict[str, str]] = []
    for event in events:
        device = event["device"]
        if event["status"] == "drift":
            drift = "\n".join(sorted(event.get("config_drift", "").splitlines()))
            if pending_drift.get(device) == drift:
                confirmed.append(event)
            else:
                pending_drift[device] = drift
                logger.info(
                    "config device=%s status=drift_pending confirmation=1/2 drift=%s",
                    device,
                    drift,
                )
            continue

        pending_drift.pop(device, None)
        confirmed.append(event)
    return confirmed


def parse_devices(value: str) -> list[str] | None:
    """Parse an optional comma-separated device allowlist."""
    devices = [device.strip() for device in value.split(",") if device.strip()]
    return devices or None


async def run_publisher() -> None:
    """Publish periodic config status observations until the process stops."""
    nats_url = os.getenv("NATS_URL", "nats://127.0.0.1:4222")
    interval = max(1.0, float(os.getenv("CONFIG_POLL_INTERVAL", "15")))
    devices = parse_devices(os.getenv("CONFIG_DEVICES", ""))
    network_dir = os.getenv("NETWORK_DIR")
    nr = create_nornir(network_dir)
    logger.info(
        "starting configuration collector interval=%gs devices=%s",
        interval,
        len(devices) if devices is not None else "all",
    )
    pending_drift: dict[str, str] = {}
    try:
        broker = await nats.connect(nats_url)
    except Exception:
        logger.exception("failed to connect to NATS url=%s", nats_url)
        raise
    try:
        logger.info("connected to NATS url=%s", nats_url)
        while True:
            observed_events = collect_config_events(nr, devices)
            events = confirm_config_drift(observed_events, pending_drift)
            for event in events:
                try:
                    await broker.publish("telemetry.config", json.dumps(event).encode("utf-8"))
                except Exception:
                    logger.exception(
                        "failed to publish configuration event device=%s",
                        event.get("device", "unknown"),
                    )
                    raise
                log = logger.error if event["status"] == "error" else logger.info
                log(
                    "config device=%s status=%s drift=%s error=%s",
                    event["device"],
                    event["status"],
                    bool(event.get("config_drift")),
                    event.get("error", "-"),
                )
            await broker.flush()
            await asyncio.sleep(interval)
    finally:
        await broker.close()
        logger.info("configuration collector stopped")


if __name__ == "__main__":
    logging.getLogger("paramiko").setLevel(logging.WARNING)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    asyncio.run(run_publisher())