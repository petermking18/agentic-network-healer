"""Publish periodic topology-host ping results to NATS."""

import asyncio
import ipaddress
import json
import logging
import os
from pathlib import Path
from typing import Any

import nats
import yaml

from shared.probes import run_host_ping_probe


DEFAULT_PROBE_PAIRS = (
    ("h1a", "h3a"), 
    ("h1a", "h3b"),
    ("h1b", "h3a"), 
    ("h1b", "h3b")
)
DEFAULT_ENDPOINTS_CONFIG = Path(__file__).resolve().parents[2] / "network" / "endpoints.yaml"
logger = logging.getLogger(__name__)


def parse_probe_pairs(value: str) -> list[tuple[str, str]]:
    """Parse comma-separated source-host=target-host probe pairs."""
    if not value.strip():
        return list(DEFAULT_PROBE_PAIRS)
    pairs: list[tuple[str, str]] = []
    for item in value.split(","):
        if "=" not in item:
            raise ValueError(f"Invalid probe pair: {item}")
        source, target = item.split("=", 1)
        pairs.append((source.strip(), target.strip()))
    return pairs


def load_host_ips(path: str | Path | None = None) -> dict[str, str]:
    """Load and validate host IPv4 addresses from the shared endpoint config."""
    config_path = Path(
        path or os.getenv("ENDPOINTS_CONFIG", str(DEFAULT_ENDPOINTS_CONFIG))
    )
    with config_path.open(encoding="utf-8") as endpoint_file:
        config: Any = yaml.safe_load(endpoint_file)

    hosts = config.get("hosts") if isinstance(config, dict) else None
    if not isinstance(hosts, dict) or not hosts:
        raise ValueError(f"Endpoint config {config_path} must define a non-empty hosts mapping")

    host_ips: dict[str, str] = {}
    for host, details in hosts.items():
        address = details.get("ipv4") if isinstance(details, dict) else None
        if not isinstance(host, str) or not isinstance(address, str):
            raise ValueError(f"Endpoint config entry {host!r} must define an ipv4 string")
        try:
            ipaddress.IPv4Address(address)
        except ipaddress.AddressValueError as error:
            raise ValueError(f"Invalid IPv4 address for {host}: {address}") from error
        host_ips[host] = address
    return host_ips


def resolve_probe_pairs(
    pairs: list[tuple[str, str]], host_ips: dict[str, str]
) -> list[tuple[str, str, str, str]]:
    """Resolve named probe endpoints to source and target IPv4 addresses."""
    resolved_pairs = []
    for source_host, target_host in pairs:
        try:
            source_ip = host_ips[source_host]
            target_ip = host_ips[target_host]
        except KeyError as error:
            raise ValueError(f"Unknown probe host: {error.args[0]}") from error
        resolved_pairs.append((source_host, source_ip, target_host, target_ip))
    return resolved_pairs


async def run_publisher() -> None:
    """Publish probe measurements at a fixed interval until stopped."""
    url = os.getenv("NATS_URL", "nats://127.0.0.1:4222")
    interval = max(0.1, float(os.getenv("PROBE_INTERVAL", "15")))
    count = max(1, int(os.getenv("PROBE_COUNT", "5")))
    host_ips = load_host_ips()
    pairs = resolve_probe_pairs(parse_probe_pairs(os.getenv("PROBE_PAIRS", "")), host_ips)
    logger.info(
        "starting ICMP probe publisher interval=%gs count=%s pairs=%s",
        interval,
        count,
        len(pairs),
    )
    try:
        broker = await nats.connect(url)
    except Exception:
        logger.exception("failed to connect to NATS url=%s", url)
        raise

    try:
        logger.info("connected to NATS url=%s", url)
        while True:
            for source_host, source_ip, target_host, target_ip in pairs:
                try:
                    result = run_host_ping_probe(source_host, target_ip, count=count)
                    event = {
                        "source": "probe",
                        "source_host": source_host,
                        "source_ip": source_ip,
                        "target_host": target_host,
                        "target_ip": target_ip,
                        "packet_loss_pct": result.packet_loss_pct,
                        "rtt_ms": result.rtt_ms,
                    }
                except Exception as error:
                    logger.error(
                        "probe failed source=%s target=%s error=%s",
                        source_host,
                        target_host,
                        error,
                    )
                    event = {
                        "source": "probe",
                        "source_host": source_host,
                        "source_ip": source_ip,
                        "target_host": target_host,
                        "target_ip": target_ip,
                        "packet_loss_pct": 100.0,
                        "error": f"{type(error).__name__}: {error}",
                    }
                try:
                    await broker.publish("telemetry.probes", json.dumps(event).encode("utf-8"))
                except Exception:
                    logger.exception(
                        "failed to publish probe event source=%s target=%s",
                        source_host,
                        target_host,
                    )
                    raise
                origin = f"{source_host} ({source_ip})"
                destination = f"{target_host} ({target_ip})"
                logger.info(
                    "probe %s -> %s loss=%s%% rtt_ms=%s",
                    origin,
                    destination,
                    event["packet_loss_pct"],
                    event.get("rtt_ms", "n/a"),
                )
            await broker.flush()
            await asyncio.sleep(interval)
    finally:
        await broker.close()
        logger.info("ICMP probe publisher stopped")


if __name__ == "__main__":
    logging.getLogger("paramiko").setLevel(logging.WARNING)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    asyncio.run(run_publisher())