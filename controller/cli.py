import argparse
import os

from .agent import DriftRemediationAgent
from .monitoring import Gatekeeper, run_monitor
from .nornir import create_nornir


def build_parser() -> argparse.ArgumentParser:
    """Build the controller configuration parser."""
    parser = argparse.ArgumentParser(
        description="Run the agentic network controller."
    )
    parser.add_argument("--devices", nargs="+", help="Limit monitoring to named devices")
    parser.add_argument("--workers", type=int, default=10, help="Nornir worker count")
    parser.add_argument(
        "--agent-model",
        default=os.getenv("AGENT_MODEL", "openai:gpt-4o-mini"),
        help="LangChain model identifier (default: AGENT_MODEL or openai:gpt-4o-mini)",
    )
    parser.add_argument("--poll-interval", type=float, default=30.0, help="Monitoring polling interval in seconds")
    parser.add_argument(
        "--nats-url",
        default=os.getenv("NATS_URL", "nats://127.0.0.1:4222"),
        help="NATS server URL (default: NATS_URL or nats://127.0.0.1:4222)",
    )
    parser.add_argument("--cooldown", type=float, default=300.0, help="Cooldown between alerts per source and scope")
    parser.add_argument("--loss-threshold", type=float, default=5.0, help="Packet-loss percentage that triggers an alert")
    parser.add_argument("--rtt-threshold", type=float, default=50.0, help="RTT in milliseconds that triggers an alert")
    return parser


def main() -> None:
    """Run the configured polling and telemetry controller."""
    parser = build_parser()
    args = parser.parse_args()

    nr = create_nornir(args.workers)
    nr.config.runner.options["num_workers"] = args.workers
    agent = DriftRemediationAgent(nr, model_name=args.agent_model)
    gatekeeper = Gatekeeper(
        packet_loss_threshold_pct=max(0.0, args.loss_threshold),
        rtt_threshold_ms=max(0.0, args.rtt_threshold),
        cooldown_seconds=max(0.0, args.cooldown),
    )
    run_monitor(
        nr,
        devices=args.devices,
        poll_interval=max(0.1, args.poll_interval),
        gatekeeper=gatekeeper,
        agent=agent,
        nats_url=args.nats_url,
    )


if __name__ == "__main__":
    main()
