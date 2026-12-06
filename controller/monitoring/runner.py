import logging
import os
from threading import Lock
from time import sleep

from controller.monitoring.gatekeeper import Gatekeeper


logger = logging.getLogger(__name__)


def _log_gatekeeper_decision(decision) -> None:
    """Log actionable decisions and optionally log no-action decisions."""
    include_no_action = os.getenv(
        "CONTROLLER_LOG_NO_ACTION_DECISIONS", "false"
    ).strip().lower() in {"1", "true", "yes", "on"}
    if decision.action == "none" and not include_no_action:
        return

    signal = decision.signal
    source = signal.source if signal is not None else "unknown"
    device = signal.device if signal is not None else "unknown"
    scope = signal.interface if signal is not None else None
    source_host = signal.source_host if signal is not None else None
    target_host = signal.target_host if signal is not None else None
    packet_loss_pct = signal.packet_loss_pct if signal is not None else None
    rtt_ms = signal.rtt_ms if signal is not None else None
    config_drift = bool(signal.config_drift) if signal is not None else False
    logger.info(
        "gatekeeper decision=%s source=%s device=%s scope=%s "
        "source_host=%s target_host=%s "
        "packet_loss_pct=%s rtt_ms=%s config_drift=%s reason=%s",
        decision.action,
        source,
        device,
        scope or "-",
        source_host or "-",
        target_host or "-",
        packet_loss_pct,
        rtt_ms,
        config_drift,
        decision.reason,
    )


def run_monitor(
    gatekeeper: Gatekeeper,
    agent=None,
    nats_url: str | None = None,
    traffic_agent=None,
) -> None:
    """Consume broker events and dispatch drift or traffic-engineering work."""
    if not nats_url:
        raise ValueError("NATS URL is required for event-driven monitoring")

    from controller.monitoring.nats_consumer import NatsTelemetryConsumer
    agent_lock = Lock()
    def handle_decision(decision) -> None:
        """Log a decision and dispatch its remediation or recovery check."""
        _log_gatekeeper_decision(decision)
        signal = decision.signal
        device = signal.device if signal is not None else "unknown"
        if signal is not None and signal.source == "probe" and traffic_agent is not None:
            try:
                with agent_lock:
                    if decision.action == "invoke-agent":
                        logger.info("traffic agent invocation started device=%s", device)
                        traffic_agent.invoke(signal)
                        logger.info("traffic agent invocation completed device=%s", device)
                    elif decision.action == "recovery":
                        report = traffic_agent.on_probe(signal)
                        if report:
                            logger.info("traffic recovery check device=%s report=%s", device, report)
            except Exception as error:
                logger.exception(
                    "traffic agent operation failed device=%s error_type=%s",
                    device,
                    type(error).__name__,
                )
            return

        if (
            decision.action == "invoke-agent"
            and signal is not None
            and signal.source == "reconciliation"
            and agent is not None
        ):
            try:
                with agent_lock:
                    logger.info("agent invocation started device=%s", device)
                    report = agent.invoke(signal)
                    logger.info("agent invocation completed device=%s report=%s", device, report)
            except Exception as error:
                logger.exception(
                    "agent invocation failed device=%s error_type=%s",
                    device,
                    type(error).__name__,
                )

    consumer = NatsTelemetryConsumer(
        gatekeeper=gatekeeper,
        url=nats_url,
        on_decision=handle_decision,
    )
    consumer.start()
    logger.info("monitor started nats_url=%s", nats_url)
    try:
        while True:
            sleep(1)
    except KeyboardInterrupt:
        if consumer is not None:
            consumer.stop()
        logger.info("monitor stopped")
