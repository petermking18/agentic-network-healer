import sys

from controller.nornir import create_nornir
from controller.reconciliation.runner import set_ospf_interface_cost


DEVICE = "R2"
INTERFACE = "eth2"
DRIFTED_COST = 1000


def main() -> int:
    """Apply OSPF cost drift to R2 eth2 and report whether it succeeded."""
    try:
        nr = create_nornir()
        results = nr.filter(name=DEVICE).run(
            task=set_ospf_interface_cost,
            interface=INTERFACE,
            cost=DRIFTED_COST,
        )
        device_results = results.get(DEVICE)
        if not device_results:
            raise RuntimeError(f"No result returned for target device {DEVICE}.")

        result = device_results[-1]
        if result.failed:
            raise RuntimeError(str(result.result))
    except Exception as error:
        print(
            f"Failed to apply config drift on {DEVICE} {INTERFACE}: {error}",
            file=sys.stderr,
        )
        return 1

    print(
        f"Applied config drift: {DEVICE} {INTERFACE} OSPF cost set to {DRIFTED_COST}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())