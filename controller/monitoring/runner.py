from time import sleep

from controller.monitoring.gatekeeper import Gatekeeper


def run_monitor(
    gatekeeper: Gatekeeper,
    agent=None,
    nats_url: str | None = None,
) -> None:
    """Consume broker events and remediate actionable configuration drift."""
    if not nats_url:
        raise ValueError("NATS URL is required for event-driven monitoring")

    from controller.monitoring.nats_consumer import NatsTelemetryConsumer

    def handle_decision(decision) -> None:
        """Log one gatekeeper decision and invoke drift remediation when selected."""
        signal = decision.signal
        source = signal.source if signal is not None else "unknown"
        device = signal.device if signal is not None else "unknown"
        print(f"broker {source} {device}: {decision.action} - {decision.reason}", flush=True)
        if (
            decision.action == "invoke-agent"
            and signal is not None
            and signal.source == "reconciliation"
            and agent is not None
        ):
            try:
                report = agent.invoke(signal)
                print(f"agent {device}: {report}", flush=True)
            except Exception as error:
                print(f"agent {device}: failed - {type(error).__name__}: {error}", flush=True)

    consumer = NatsTelemetryConsumer(
        gatekeeper=gatekeeper,
        url=nats_url,
        on_decision=handle_decision,
    )
    consumer.start()
    print(f"NATS event consumer started at {nats_url}", flush=True)
    try:
        while True:
            sleep(1)
    except KeyboardInterrupt:
        if consumer is not None:
            consumer.stop()
        print("Monitoring stopped")
