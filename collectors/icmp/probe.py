"""Run ICMP measurements from topology hosts over SSH."""

import re
from dataclasses import dataclass

from netmiko import ConnectHandler


PING_IDENTIFIER = 4242


@dataclass(frozen=True)
class ProbeResult:
    """Represent packet-loss and RTT measurements from one ping."""

    target: str
    transmitted: int
    received: int
    packet_loss_pct: float
    rtt_ms: float | None


def parse_ping_output(output: str, target: str) -> ProbeResult:
    """Parse the summary from a Linux ping command."""
    loss_match = re.search(r"([\d.]+)%\s*(?:packet\s*)?loss", output, re.IGNORECASE)
    transmitted_match = re.search(r"(\d+)\s+(?:packets?\s+)?transmitted", output, re.IGNORECASE)
    received_match = re.search(r"(\d+)\s+(?:packets?\s+)?received", output, re.IGNORECASE)

    if not loss_match:
        raise ValueError("Could not parse ping packet loss")

    transmitted = int(transmitted_match.group(1)) if transmitted_match else 0
    received = int(received_match.group(1)) if received_match else 0
    packet_loss_pct = float(loss_match.group(1))

    rtt_match = re.search(r"(?:rtt|round-trip)[^=]*=\s*[^/]+/([^/]+)/", output, re.IGNORECASE)
    rtt_ms = float(rtt_match.group(1)) if rtt_match else None
    return ProbeResult(target, transmitted, received, packet_loss_pct, rtt_ms)


def run_host_ping_probe(
    source: str,
    target: str,
    count: int = 5,
    username: str = "admin",
    password: str = "admin",
) -> ProbeResult:
    """Run a flow-pinned ping from a Containerlab host and return its measurements."""
    if count < 1:
        raise ValueError("Ping count must be at least 1")

    connection = ConnectHandler(
        device_type="linux",
        host=f"clab-network-{source}",
        username=username,
        password=password,
    )
    try:
        ping_timeout = 2
        command_output = connection.send_command(
            f"ping -e {PING_IDENTIFIER} -c {count} -W {ping_timeout} {target}",
            read_timeout=count * ping_timeout + 5,
        )
    finally:
        connection.disconnect()

    output = "\n".join(str(line) for line in command_output) if isinstance(command_output, list) else str(command_output)
    if "packet loss" not in output.lower() and "packets transmitted" not in output.lower():
        raise RuntimeError(f"Ping probe failed: {output.strip() or 'no output'}")
    return parse_ping_output(output, target)