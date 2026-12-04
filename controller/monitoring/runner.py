from time import sleep

from controller.monitoring.gatekeeper import Gatekeeper, HealthSignal


def run_monitor(
    nr,
    devices: list[str] | None,
    poll_interval: float,
    gatekeeper: Gatekeeper,
    agent=None,
    nats_url: str | None = None,
) -> None:
    """Poll health signals and optionally remediate actionable config drift."""
    from controller.reconciliation import reconcile

    consumer = None
    if nats_url:
        from controller.monitoring.nats_consumer import NatsTelemetryConsumer

        consumer = NatsTelemetryConsumer(
            gatekeeper=gatekeeper,
            url=nats_url,
            on_decision=lambda decision: print(
                f"broker {decision.signal.source if decision.signal else 'unknown'}: "
                f"{decision.action} - {decision.reason}"
            ),
        )
        consumer.start()
        print(f"NATS telemetry consumer started at {nats_url}")
    print(f"Monitoring configuration drift every {poll_interval}s")
    try:
        while True:
            reconciliation_results = reconcile(nr, devices=devices, apply=False)
            for result in reconciliation_results:
                if result.error:
                    print(f"reconciliation {result.device}: error - {result.error}")
                    continue
                signal = HealthSignal(
                    source="reconciliation",
                    device=result.device,
                    config_drift=result.drift or None,
                )
                decision = gatekeeper.evaluate(signal)
                print(f"reconciliation {result.device}: {decision.action} - {decision.reason}")
                if decision.action == "invoke-agent" and agent is not None:
                    try:
                        report = agent.invoke(signal)
                        print(f"agent {result.device}: {report}")
                    except Exception as error:
                        print(f"agent {result.device}: failed - {type(error).__name__}: {error}")

            sleep(poll_interval)
    except KeyboardInterrupt:
        if consumer is not None:
            consumer.stop()
        print("Monitoring stopped")
