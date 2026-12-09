"""Reusable ICMP probe execution and output parsing."""

import os
import re
from dataclasses import dataclass

from netmiko import ConnectHandler


PING_IDENTIFIER = 4242
PATH_VALIDATION_PING_IDENTIFIER = 4243


@dataclass(frozen=True)
class ProbeResult:
    """Represent packet-loss and RTT measurements from one ping."""

    target: str
    transmitted: int
    received: int
    packet_loss_pct: float
    rtt_ms: float | None

    def is_healthy(self, maximum_loss_pct: float = 5.0) -> bool:
        """Return whether the measurement meets the packet-loss threshold."""
        return self.packet_loss_pct <= maximum_loss_pct


def parse_ping_output(output: str, target: str) -> ProbeResult:
    """Parse common Linux and network-device ping summaries."""
    loss_match = re.search(r"([\d.]+)%\s*(?:packet\s*)?loss", output, re.IGNORECASE)
    success_match = re.search(r"success rate is (\d+(?:\.\d+)?) percent", output, re.IGNORECASE)
    transmitted_match = re.search(r"(\d+)\s+(?:packets?\s+)?transmitted", output, re.IGNORECASE)
    received_match = re.search(r"(\d+)\s+(?:packets?\s+)?received", output, re.IGNORECASE)
    ratio_match = re.search(r"\((\d+)\s*/\s*(\d+)\)", output)

    if ratio_match:
        received = int(ratio_match.group(1))
        transmitted = int(ratio_match.group(2))
    else:
        transmitted = int(transmitted_match.group(1)) if transmitted_match else 0
        received = int(received_match.group(1)) if received_match else 0

    if loss_match:
        packet_loss_pct = float(loss_match.group(1))
    elif success_match:
        packet_loss_pct = 100.0 - float(success_match.group(1))
    elif transmitted:
        packet_loss_pct = 100.0 * (transmitted - received) / transmitted
    else:
        raise ValueError("Could not parse ping packet loss")

    rtt_match = re.search(r"(?:rtt|round-trip)[^=]*=\s*[^/]+/([^/]+)/", output, re.IGNORECASE)
    rtt_ms = float(rtt_match.group(1)) if rtt_match else None
    return ProbeResult(target, transmitted, received, packet_loss_pct, rtt_ms)


def run_host_ping_probe(
    source: str,
    target: str,
    count: int = 5,
    username: str | None = None,
    password: str | None = None,
    identifier: int = PING_IDENTIFIER,
) -> ProbeResult:
    """Run a ping from a topology host over SSH."""
    if count < 1:
        raise ValueError("Ping count must be at least 1")

    connection = ConnectHandler(**{
        "device_type": "linux",
        "host": f"clab-network-{source}",
        "username": username or os.getenv("LAB_HOST_USERNAME", "admin"),
        "password": password or os.getenv("LAB_HOST_PASSWORD", "admin"),
    })
    try:
        ping_timeout = 2
        command_output = connection.send_command(
            f"ping -e {identifier} -c {count} -W {ping_timeout} {target}",
            read_timeout=count * ping_timeout + 5,
        )
    finally:
        connection.disconnect()

    output = "\n".join(str(line) for line in command_output) if isinstance(command_output, list) else str(command_output)
    return parse_ping_output(output, target)


def run_host_traceroute(
    source: str,
    target: str,
    username: str | None = None,
    password: str | None = None,
    max_hops: int = 8,
) -> str:
    """Run a numeric traceroute from a topology host over SSH."""
    connection = ConnectHandler(**{
        "device_type": "linux",
        "host": f"clab-network-{source}",
        "username": username or os.getenv("LAB_HOST_USERNAME", "admin"),
        "password": password or os.getenv("LAB_HOST_PASSWORD", "admin"),
    })
    try:
        output = connection.send_command(
            f"sudo -n traceroute -n -m {max_hops} -w 1 {target}",
            read_timeout=max_hops + 7,
        )
    finally:
        connection.disconnect()
    return str(output)