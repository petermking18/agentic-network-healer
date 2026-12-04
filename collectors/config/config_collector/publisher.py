"""Poll device configuration and publish status events to NATS."""

import asyncio
import json
import os

import nats

from .poller import collect_config_events, create_nornir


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
    broker = await nats.connect(nats_url)
    try:
        print(f"Polling configuration every {interval:g}s", flush=True)
        while True:
            for event in collect_config_events(nr, devices):
                await broker.publish("telemetry.config", json.dumps(event).encode("utf-8"))
                print(
                    f"config {event['device']}: {event['status']}"
                    + (f" - {event['config_drift']}" if event.get("config_drift") else "")
                    + (f" - {event['error']}" if event.get("error") else ""),
                    flush=True,
                )
            await broker.flush()
            await asyncio.sleep(interval)
    finally:
        await broker.close()


if __name__ == "__main__":
    asyncio.run(run_publisher())