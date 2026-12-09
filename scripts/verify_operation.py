"""Verify end-to-end connectivity from h1a to h3a."""

import sys

from shared.probes import run_host_ping_probe


SOURCE_HOST = "h1a"
TARGET_HOST = "h3a"
TARGET_IP = "10.0.33.31"
PING_COUNT = 5


def main() -> int:
    """Ping h3a from h1a and return success when packet loss is acceptable."""
    try:
        result = run_host_ping_probe(SOURCE_HOST, TARGET_IP, count=PING_COUNT)
    except Exception as error:
        print(f"Ping verification failed: {error}", file=sys.stderr)
        return 1

    rtt = f"{result.rtt_ms:.1f} ms" if result.rtt_ms is not None else "n/a"
    print(
        f"{SOURCE_HOST} -> {TARGET_HOST} ({TARGET_IP}): "
        f"{result.received}/{result.transmitted} packets received, "
        f"{result.packet_loss_pct:.1f}% loss, RTT={rtt}"
    )

    if result.is_healthy():
        print("Verification successful.")
        return 0

    print("Verification failed: packet loss exceeds 5%.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
