import argparse
import subprocess
import sys
from pathlib import Path


TOPOLOGY = Path(__file__).resolve().parents[2] / "network" / "topology.clab.yml"
PACKET_LOSS = "30"
DELAY = "100ms"
LAB_NAME = "network"


def interface_has_netem(node: str, interface: str) -> bool:
    """Return whether a node interface has a netem queue discipline."""
    container = f"clab-{LAB_NAME}-{node}"
    result = subprocess.run(
        ["docker", "exec", container, "tc", "qdisc", "show", "dev", interface],
        check=False,
        capture_output=True,
        text=True,
    )
    return "netem" in result.stdout


def main() -> int:
    """Apply or clear a Containerlab impairment on a selected link."""
    parser = argparse.ArgumentParser(
        description="Apply link degradation to a selected Containerlab interface."
    )
    parser.add_argument("--node", required=True, help="Containerlab node to impair")
    parser.add_argument("--interface", required=True, help="Node interface to impair")
    parser.add_argument("--loss", default=PACKET_LOSS, help="Packet loss percentage")
    parser.add_argument("--delay", default=DELAY, help="Added delay")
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
        args.node,
        "--interface",
        args.interface,
    ]
    if not args.clear:
        command.extend(("--loss", args.loss, "--delay", args.delay))

    if args.clear and not interface_has_netem(args.node, args.interface):
        print(f"Cleared link impairment on {args.node} {args.interface}.")
        return 0

    try:
        subprocess.run(command, check=True)
    except FileNotFoundError:
        print("containerlab CLI was not found on PATH.", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as error:
        print(f"Containerlab netem {action} failed: {error}", file=sys.stderr)
        return 1

    if not args.clear:
        print(f"Applied {args.loss}% loss and {args.delay} delay to {args.node} {args.interface}.")
    else:
        print(f"Cleared link impairment on {args.node} {args.interface}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())