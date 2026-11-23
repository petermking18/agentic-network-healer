import argparse

from nornir_utils.plugins.functions import print_result

from .nornir import create_nornir
from .reconciliation import reconcile


def build_parser() -> argparse.ArgumentParser:
    """Build the reconciliation command-line parser."""
    parser = argparse.ArgumentParser(
        description="Reconcile network devices against rendered inventory templates."
    )
    parser.add_argument("--apply", action="store_true", help="Restore drift automatically")
    parser.add_argument("--devices", nargs="+", help="Device names to reconcile")
    parser.add_argument("--workers", type=int, default=10, help="Nornir worker count")
    parser.add_argument("--verify-attempts", type=int, default=5, help="Post-restore verification attempts")
    parser.add_argument("--verify-delay", type=float, default=0.5, help="Seconds between verification attempts")
    parser.add_argument("--verbose", action="store_true", help="Print raw Nornir results")
    return parser


def main() -> None:
    """Run reconciliation from command-line arguments."""
    args = build_parser().parse_args()
    nr = create_nornir(args.workers)
    nr.config.runner.options["num_workers"] = args.workers

    results = reconcile(
        nr,
        devices=args.devices,
        apply=args.apply,
        verify_attempts=max(1, args.verify_attempts),
        verify_delay=max(0.0, args.verify_delay),
    )

    failed = False
    for result in results:
        if result.drift:
            failed = True
            status = "restored" if result.restored else "drift"
            print(f"{result.device}: {status}")
            if result.drift.strip():
                print(result.drift)
        else:
            print(f"{result.device}: in-sync")

    if args.verbose:
        raw = nr.run(task=lambda task: None)
        print_result(raw)

    if (args.apply and failed) or (not args.apply and failed):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
