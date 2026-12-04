import argparse
import subprocess
import sys
from pathlib import Path


TOPOLOGY = Path(__file__).resolve().parents[2] / "network" / "topology.clab.yml"
DEVICE = "R2"
INTERFACE = "e1-2"
PACKET_LOSS = "30"
DELAY = "100ms"


def main() -> int:
    """Apply or clear a Containerlab impairment on the R2-R3 link."""
    parser = argparse.ArgumentParser(
        description="Apply link degradation on R2-R3, or clear it with --clear."
    )
    parser.add_argument(
        "--clear", action="store_true", help="Remove the link impairment."
    )
    args = parser.parse_args()
    action = "clear" if args.clear else "apply"

    command = [
        "containerlab",
        "tools",
        "netem",
        "reset" if args.clear else "set",
        "--topo",
        str(TOPOLOGY),
        "--node",
        DEVICE,
        "--interface",
        INTERFACE,
    ]
    if not args.clear:
        command.extend(("--loss", PACKET_LOSS, "--delay", DELAY))

    try:
        subprocess.run(command, check=True)
    except FileNotFoundError:
        print("containerlab CLI was not found on PATH.", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as error:
        print(f"Containerlab netem {action} failed: {error}", file=sys.stderr)
        return 1

    if not args.clear:
        print(f"Applied {PACKET_LOSS}% loss and {DELAY} delay to {DEVICE} {INTERFACE}.")
    else:
        print(f"Cleared link impairment on {DEVICE} {INTERFACE}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())