from time import sleep

from netmiko.exceptions import NetmikoAuthenticationException, NetmikoTimeoutException, ReadTimeout

from controller.monitoring.gatekeeper import Gatekeeper, HealthSignal
from controller.monitoring.probe import run_host_ping_probe


def run_monitor(
    nr,
    devices: list[str] | None,
    probe_pairs: list[tuple[str, str]] | None,
    poll_interval: float,
    probe_count: int,
    probe_username: str,
    probe_password: str,
    gatekeeper: Gatekeeper,
) -> None:
    """Poll host probes and reconciliation, printing gatekeeper decisions."""
    from controller.reconciliation import reconcile

    probe_pairs = probe_pairs or [
        ("h1a", "10.0.33.31"),
        ("h1a", "10.0.33.32"),
        ("h1b", "10.0.33.31"),
        ("h1b", "10.0.33.32"),
        ("h3a", "10.0.11.11"),
        ("h3a", "10.0.11.12"),
        ("h3b", "10.0.11.11"),
        ("h3b", "10.0.11.12"),
    ]
    print(f"Monitoring {len(probe_pairs)} host probe pairs every {poll_interval}s")
    try:
        while True:
            for source, target in probe_pairs:
                try:
                    probe = run_host_ping_probe(
                        source,
                        target,
                        count=probe_count,
                        username=probe_username,
                        password=probe_password,
                    )
                    probe_decision = gatekeeper.evaluate(HealthSignal(
                        source="probe",
                        device=source,
                        interface=target,
                        packet_loss_pct=probe.packet_loss_pct,
                        rtt_ms=probe.rtt_ms,
                    ))
                    print(f"probe {source}->{target}: {probe_decision.action} - {probe_decision.reason}")
                except (
                    OSError,
                    RuntimeError,
                    ValueError,
                    TimeoutError,
                    NetmikoAuthenticationException,
                    NetmikoTimeoutException,
                    ReadTimeout,
                ) as error:
                    probe_decision = gatekeeper.evaluate(HealthSignal(
                        source="probe",
                        device=source,
                        interface=target,
                        packet_loss_pct=100.0,
                    ))
                    print(f"probe {source}->{target}: {probe_decision.action} - probe error: {error}")

            reconciliation_results = reconcile(nr, devices=devices, apply=False)
            for result in reconciliation_results:
                decision = gatekeeper.evaluate(HealthSignal(
                    source="reconciliation",
                    device=result.device,
                    config_drift=result.drift or None,
                ))
                print(f"reconciliation {result.device}: {decision.action} - {decision.reason}")

            sleep(poll_interval)
    except KeyboardInterrupt:
        print("Monitoring stopped")
