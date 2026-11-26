import argparse
import os

from nornir_utils.plugins.functions import print_result

from .monitoring import Gatekeeper, run_monitor
from .nornir import create_nornir
from .reconciliation import reconcile


def build_parser() -> argparse.ArgumentParser:
    """Build the reconciliation and monitoring command-line parser."""
    parser = argparse.ArgumentParser(
        description="Reconcile network devices against rendered inventory templates."
    )
    parser.add_argument("--apply", action="store_true", help="Restore drift automatically")
    parser.add_argument("--devices", nargs="+", help="Device names to reconcile")
    parser.add_argument("--workers", type=int, default=10, help="Nornir worker count")
    parser.add_argument("--verify-attempts", type=int, default=5, help="Post-restore verification attempts")
    parser.add_argument("--verify-delay", type=float, default=0.5, help="Seconds between verification attempts")
    parser.add_argument("--verbose", action="store_true", help="Print raw Nornir results")
    parser.add_argument("--monitor", action="store_true", help="Run poll-based health monitoring without mutation")
    parser.add_argument(
        "--agent",
        action="store_true",
        help="Enable bounded LangChain remediation for configuration drift in monitor mode",
    )
    parser.add_argument(
        "--agent-model",
        default=os.getenv("AGENT_MODEL", "openai:gpt-4o-mini"),
        help="LangChain model identifier (default: AGENT_MODEL or openai:gpt-4o-mini)",
    )
    parser.add_argument(
        "--probe-pair",
        nargs=2,
        action="append",
        metavar=("SOURCE", "TARGET"),
        help="Topology source host and target IP; repeat for additional pairs",
    )
    parser.add_argument("--probe-count", type=int, default=5, help="Packets per ICMP probe")
    parser.add_argument("--probe-username", default="admin", help="Topology host SSH username")
    parser.add_argument("--probe-password", default="admin", help="Topology host SSH password")
    parser.add_argument("--poll-interval", type=float, default=30.0, help="Monitoring polling interval in seconds")
    parser.add_argument("--cooldown", type=float, default=300.0, help="Cooldown between alerts per source and scope")
    parser.add_argument("--loss-threshold", type=float, default=5.0, help="Packet-loss percentage that triggers an alert")
    parser.add_argument("--rtt-threshold", type=float, default=50.0, help="RTT in milliseconds that triggers an alert")
    return parser


def main() -> None:
    """Run reconciliation or monitoring from command-line arguments."""
    parser = build_parser()
    args = parser.parse_args()
    if args.agent and not args.monitor:
        parser.error("--agent requires --monitor")

    nr = create_nornir(args.workers)
    nr.config.runner.options["num_workers"] = args.workers

    if args.monitor:
        agent = None
        if args.agent:
            from .agent import DriftRemediationAgent

            agent = DriftRemediationAgent(nr, model_name=args.agent_model)
        gatekeeper = Gatekeeper(
            packet_loss_threshold_pct=max(0.0, args.loss_threshold),
            rtt_threshold_ms=max(0.0, args.rtt_threshold),
            cooldown_seconds=max(0.0, args.cooldown),
        )
        run_monitor(
            nr,
            devices=args.devices,
            probe_pairs=[tuple(pair) for pair in args.probe_pair] if args.probe_pair else None,
            poll_interval=max(0.1, args.poll_interval),
            probe_count=max(1, args.probe_count),
            probe_username=args.probe_username,
            probe_password=args.probe_password,
            gatekeeper=gatekeeper,
            agent=agent,
        )
        return

    results = reconcile(
        nr,
        devices=args.devices,
        apply=args.apply,
        verify_attempts=max(1, args.verify_attempts),
        verify_delay=max(0.0, args.verify_delay),
    )

    failed = False
    for result in results:
        if result.error:
            failed = True
            print(f"{result.device}: error - {result.error}")
            continue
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
