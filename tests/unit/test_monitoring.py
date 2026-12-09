import logging
import json

from controller.monitoring.gatekeeper import Gatekeeper, GatekeeperDecision, HealthSignal
from controller.monitoring.runner import _log_gatekeeper_decision, run_monitor
from shared.probes import parse_ping_output, run_host_ping_probe


def test_loss_threshold_is_strict():
    gatekeeper = Gatekeeper(packet_loss_threshold_pct=5.0)
    at_limit = gatekeeper.evaluate(HealthSignal("probe", "h1a", packet_loss_pct=5.0))
    assert at_limit.action == "none"

    gatekeeper = Gatekeeper(packet_loss_threshold_pct=5.0)
    over_limit = gatekeeper.evaluate(HealthSignal("probe", "h1a", packet_loss_pct=5.1))
    assert over_limit.action == "invoke-agent"


def test_rtt_threshold_is_strict():
    gatekeeper = Gatekeeper(rtt_threshold_ms=50.0)
    at_limit = gatekeeper.evaluate(HealthSignal("probe", "h1a", rtt_ms=50.0))
    assert at_limit.action == "none"

    gatekeeper = Gatekeeper(rtt_threshold_ms=50.0)
    over_limit = gatekeeper.evaluate(HealthSignal("probe", "h1a", rtt_ms=50.1))
    assert over_limit.action == "invoke-agent"


def test_config_drift_is_actionable():
    gatekeeper = Gatekeeper()
    decision = gatekeeper.evaluate(HealthSignal("reconciliation", "R2", config_drift="ip ospf cost 1000"))
    assert decision.action == "invoke-agent"
    assert "configuration drift" in decision.reason


def test_no_action_gatekeeper_decisions_are_omitted_by_default(caplog, monkeypatch):
    """Keep normal gatekeeper decisions out of controller logs by default."""
    monkeypatch.delenv("CONTROLLER_LOG_NO_ACTION_DECISIONS", raising=False)
    decision = GatekeeperDecision(
        "none",
        "Within thresholds",
        HealthSignal(
            "probe",
            "R1",
            packet_loss_pct=0.0,
            source_host="h1a",
            target_host="h3a",
        ),
    )

    with caplog.at_level(logging.INFO):
        _log_gatekeeper_decision(decision)

    assert not caplog.records


def test_no_action_gatekeeper_decisions_can_be_enabled(caplog, monkeypatch):
    """Include normal gatekeeper decisions when the container switch is enabled."""
    monkeypatch.setenv("CONTROLLER_LOG_NO_ACTION_DECISIONS", "true")
    decision = GatekeeperDecision(
        "none",
        "Within thresholds",
        HealthSignal(
            "probe",
            "R1",
            packet_loss_pct=0.0,
            source_host="h1a",
            target_host="h3a",
        ),
    )

    with caplog.at_level(logging.INFO):
        _log_gatekeeper_decision(decision)

    assert "gatekeeper decision=none" in caplog.text
    assert "source_host=h1a target_host=h3a" in caplog.text
    assert "packet_loss_pct=0.0" in caplog.text


def test_monitor_invokes_agent_for_actionable_config_event(monkeypatch, caplog):
    """Pass an actionable broker drift decision to the agent exactly once."""
    invoked = []
    consumer_options = {}

    class RecordingAgent:
        """Record config drift signals sent by the monitor."""

        def invoke(self, signal):
            """Record one signal and return a test incident summary."""
            invoked.append(signal)
            return "restored and verified"

    class FakeConsumer:
        """Capture the event callback and simulate one actionable config event."""

        def __init__(self, gatekeeper, url, on_decision):
            """Store the configured gatekeeper, broker URL, and callback."""
            consumer_options.update(gatekeeper=gatekeeper, url=url)
            self.on_decision = on_decision

        def start(self):
            """Deliver a drift event decision to the monitor callback."""
            signal = HealthSignal(
                source="reconciliation",
                device="R1",
                config_drift="interface Ethernet2 drift",
            )
            self.on_decision(GatekeeperDecision("invoke-agent", "configuration drift", signal))

        def stop(self):
            """Record cooperative monitor shutdown."""
            consumer_options["stopped"] = True

    monkeypatch.setattr("controller.monitoring.nats_consumer.NatsTelemetryConsumer", FakeConsumer)
    monkeypatch.setattr(
        "controller.monitoring.runner.sleep",
        lambda _: (_ for _ in ()).throw(KeyboardInterrupt()),
    )

    with caplog.at_level(logging.INFO):
        run_monitor(
            gatekeeper=Gatekeeper(),
            agent=RecordingAgent(),
            nats_url="nats://broker:4222",
        )

    assert len(invoked) == 1
    assert invoked[0].device == "R1"
    assert invoked[0].config_drift == "interface Ethernet2 drift"
    assert consumer_options["url"] == "nats://broker:4222"
    assert consumer_options["stopped"] is True
    assert "config_drift='interface Ethernet2 drift'" in caplog.text
    assert "report=restored and verified" in caplog.text


def test_monitor_routes_probe_alert_and_healthy_follow_up_to_traffic_agent(monkeypatch, caplog):
    """Invoke traffic remediation on alerts and recovery checks on later probes."""
    calls = []

    class RecordingTrafficAgent:
        """Record traffic incidents and follow-up probe observations."""

        def invoke(self, signal):
            """Record one actionable probe alert."""
            calls.append(("invoke", signal))
            return "steered and verified"

        def on_probe(self, signal):
            """Record one healthy follow-up signal."""
            calls.append(("retest", signal))
            return "original path retested"

    class FakeConsumer:
        """Deliver one alert and one healthy probe through the monitor callback."""

        def __init__(self, gatekeeper, url, on_decision):
            self.on_decision = on_decision

        def start(self):
            signal = HealthSignal(
                "probe",
                "R1",
                packet_loss_pct=30.0,
                source_host="h1a",
                target_host="h3a",
                target_ip="10.0.33.31",
            )
            self.on_decision(GatekeeperDecision("invoke-agent", "packet loss 30%", signal))
            healthy = HealthSignal(
                "probe",
                "R1",
                packet_loss_pct=0.0,
                source_host="h1a",
                target_host="h3a",
                target_ip="10.0.33.31",
            )
            self.on_decision(GatekeeperDecision("recovery", "Anomaly cleared", healthy))

        def stop(self):
            pass

    monkeypatch.setattr("controller.monitoring.nats_consumer.NatsTelemetryConsumer", FakeConsumer)
    monkeypatch.setattr(
        "controller.monitoring.runner.sleep",
        lambda _: (_ for _ in ()).throw(KeyboardInterrupt()),
    )

    with caplog.at_level(logging.INFO):
        run_monitor(
            gatekeeper=Gatekeeper(),
            nats_url="nats://broker:4222",
            traffic_agent=RecordingTrafficAgent(),
        )

    assert [kind for kind, _ in calls] == ["invoke", "retest"]
    assert "traffic agent invocation completed" in caplog.text
    assert "report=steered and verified" in caplog.text
    assert "source_host=h1a target_host=h3a" in caplog.text
    assert "traffic recovery check" in caplog.text
    assert "report=original path retested" in caplog.text


def test_monitor_rechecks_persisted_overrides_after_restart_hysteresis(monkeypatch):
    """Periodically reassess persisted steering after stable probes."""
    calls = []

    class RecordingTrafficAgent:
        """Record restart recovery checks for a persisted flow override."""

        def has_overrides_for_probe(self, signal):
            """Report that the fixture flow has persisted steering state."""
            return signal.source_host == "h1a"

        def on_probe(self, signal):
            """Record one recovery review."""
            calls.append(signal)
            return "override reassessed"

    class FakeConsumer:
        """Deliver stable healthy samples for one flow after controller startup."""

        def __init__(self, gatekeeper, url, on_decision):
            self.on_decision = on_decision

        def start(self):
            signal = HealthSignal(
                "probe",
                "end-to-end",
                packet_loss_pct=0.0,
                rtt_ms=10.0,
                source_host="h1a",
                target_host="h3a",
                target_ip="10.0.33.31",
            )
            for _ in range(6):
                self.on_decision(GatekeeperDecision("none", "Within thresholds", signal))

        def stop(self):
            pass

    monkeypatch.setattr("controller.monitoring.nats_consumer.NatsTelemetryConsumer", FakeConsumer)
    monkeypatch.setattr(
        "controller.monitoring.runner.sleep",
        lambda _: (_ for _ in ()).throw(KeyboardInterrupt()),
    )

    run_monitor(
        gatekeeper=Gatekeeper(recovery_samples=3),
        nats_url="nats://broker:4222",
        traffic_agent=RecordingTrafficAgent(),
    )

    assert len(calls) == 2
    assert calls[0].source_host == "h1a"
    assert calls[1].source_host == "h1a"


def test_recovery_clears_active_anomaly():
    gatekeeper = Gatekeeper()
    assert gatekeeper.evaluate(HealthSignal("probe", "h1a", packet_loss_pct=10)).action == "invoke-agent"

    healthy_signal = HealthSignal("probe", "h1a", packet_loss_pct=0)
    assert gatekeeper.evaluate(healthy_signal).action == "none"
    assert gatekeeper.evaluate(healthy_signal).action == "none"
    decision = gatekeeper.evaluate(healthy_signal)
    assert decision.action == "recovery"


def test_anomaly_resets_consecutive_recovery_samples():
    gatekeeper = Gatekeeper()
    degraded = HealthSignal("probe", "h1a", packet_loss_pct=10)
    healthy = HealthSignal("probe", "h1a", packet_loss_pct=0)

    assert gatekeeper.evaluate(degraded).action == "invoke-agent"
    assert gatekeeper.evaluate(healthy).action == "none"
    assert gatekeeper.evaluate(degraded).action == "none"
    assert gatekeeper.evaluate(healthy).action == "none"
    assert gatekeeper.evaluate(healthy).action == "none"
    assert gatekeeper.evaluate(healthy).action == "recovery"


def test_probe_recovery_is_scoped_to_source_host():
    gatekeeper = Gatekeeper()
    degraded_h1b = HealthSignal(
        "probe",
        "R1",
        "10.0.33.31",
        packet_loss_pct=60,
        source_host="h1b",
    )
    healthy_h1a = HealthSignal(
        "probe",
        "R1",
        "10.0.33.31",
        packet_loss_pct=0,
        source_host="h1a",
    )
    recovered_h1b = HealthSignal(
        "probe",
        "R1",
        "10.0.33.31",
        packet_loss_pct=0,
        source_host="h1b",
    )

    assert gatekeeper.evaluate(degraded_h1b).action == "invoke-agent"
    assert gatekeeper.evaluate(healthy_h1a).action == "none"
    assert gatekeeper.evaluate(recovered_h1b).action == "none"
    assert gatekeeper.evaluate(recovered_h1b).action == "none"
    assert gatekeeper.evaluate(recovered_h1b).action == "recovery"


def test_cooldown_suppresses_repeat_but_not_new_scope():
    now = [100.0]
    gatekeeper = Gatekeeper(cooldown_seconds=300, clock=lambda: now[0])

    first = gatekeeper.evaluate(HealthSignal("probe", "R2", "eth3", packet_loss_pct=10))
    repeat = gatekeeper.evaluate(HealthSignal("probe", "R2", "eth3", packet_loss_pct=10))
    new_scope = gatekeeper.evaluate(HealthSignal("probe", "R4", "eth3", packet_loss_pct=10))

    assert first.action == "invoke-agent"
    assert repeat.action == "none"
    assert new_scope.action == "invoke-agent"


def test_probe_cooldown_suppresses_other_flows_on_same_device():
    """Coalesce probe alerts from separate flows into one device incident."""
    gatekeeper = Gatekeeper(cooldown_seconds=300, clock=lambda: 100.0)
    first_flow = HealthSignal(
        "probe",
        "R1",
        "10.0.33.32",
        packet_loss_pct=40,
        source_host="h1a",
        target_host="h3b",
    )
    second_flow = HealthSignal(
        "probe",
        "R1",
        "10.0.33.31",
        packet_loss_pct=40,
        source_host="h1b",
        target_host="h3a",
    )

    first = gatekeeper.evaluate(first_flow)
    second = gatekeeper.evaluate(second_flow)

    assert first.action == "invoke-agent"
    assert second.action == "none"
    assert "cooldown" in second.reason


def test_cooldown_expires():
    now = [100.0]
    gatekeeper = Gatekeeper(cooldown_seconds=300, clock=lambda: now[0])

    gatekeeper.evaluate(HealthSignal("probe", "R2", "eth3", packet_loss_pct=10))
    now[0] = 399.0
    suppressed = gatekeeper.evaluate(HealthSignal("probe", "R2", "eth3", packet_loss_pct=10))
    assert suppressed.action == "none"

    now[0] = 400.0
    invoked = gatekeeper.evaluate(HealthSignal("probe", "R2", "eth3", packet_loss_pct=10))
    assert invoked.action == "invoke-agent"


def test_host_ping_probe_runs_ssh_command(monkeypatch):
    calls = {}

    class FakeConnection:
        def send_command(self, command, read_timeout):
            calls["command"] = command
            calls["read_timeout"] = read_timeout
            return "5 packets transmitted, 5 received, 0% packet loss\nrtt min/avg/max/mdev = 1/2/3/1 ms"

        def disconnect(self):
            calls["disconnected"] = True

    def fake_connect_handler(**kwargs):
        calls["handler"] = kwargs
        return FakeConnection()

    monkeypatch.setattr("shared.probes.ConnectHandler", fake_connect_handler)

    result = run_host_ping_probe("h1a", "10.0.33.31", count=5)

    assert calls["handler"]["host"] == "clab-network-h1a"
    assert calls["handler"]["username"] == "admin"
    assert calls["command"] == "ping -e 4242 -c 5 -W 2 10.0.33.31"
    assert calls["read_timeout"] == 15
    assert calls["disconnected"] is True
    assert result.packet_loss_pct == 0


def test_host_ping_probe_normalizes_list_output(monkeypatch):
    class FakeConnection:
        def send_command(self, command, read_timeout):
            return [
                "5 packets transmitted, 5 received, 0% packet loss",
                "rtt min/avg/max/mdev = 1/2/3/1 ms",
            ]

        def disconnect(self):
            pass

    monkeypatch.setattr(
        "shared.probes.ConnectHandler",
        lambda **kwargs: FakeConnection(),
    )

    result = run_host_ping_probe("h1a", "10.0.33.31")

    assert result.packet_loss_pct == 0
    assert result.rtt_ms == 2


def test_host_traceroute_runs_numeric_command(monkeypatch):
    from shared.probes import run_host_traceroute

    calls = {}

    class FakeConnection:
        """Capture the traceroute command and return stable fake output."""

        def send_command(self, command, read_timeout):
            """Record one command and return a synthetic hop."""
            calls["command"] = command
            calls["read_timeout"] = read_timeout
            return "1 10.0.11.1"

        def disconnect(self):
            """Record an orderly SSH disconnect."""
            calls["disconnected"] = True

    monkeypatch.setattr("shared.probes.ConnectHandler", lambda **kwargs: FakeConnection())

    assert run_host_traceroute("h1a", "10.0.33.31") == "1 10.0.11.1"
    assert calls["command"] == "sudo -n traceroute -n -m 8 -w 1 10.0.33.31"
    assert calls["read_timeout"] == 15
    assert calls["disconnected"] is True


def test_ping_output_parser():
    output = """
5 packets transmitted, 5 received, 0% packet loss, time 4081ms
rtt min/avg/max/mdev = 10.104/12.345/15.123/1.234 ms
"""
    result = parse_ping_output(output, "10.0.33.31")

    assert result.transmitted == 5
    assert result.received == 5
    assert result.packet_loss_pct == 0
    assert result.rtt_ms == 12.345


def test_normalize_probe_event():
    from controller.monitoring.events import normalize_probe_event

    signal = normalize_probe_event({
        "source": "probe",
        "packet_loss_pct": 12.5,
        "rtt_ms": 55.2,
        "source_host": "h1a",
        "source_ip": "10.0.11.11",
        "target_host": "h3a",
        "target_ip": "10.0.33.31",
    })

    assert signal.source == "probe"
    assert signal.device == "end-to-end"
    assert signal.interface == "10.0.33.31"
    assert signal.packet_loss_pct == 12.5
    assert signal.rtt_ms == 55.2
    assert signal.source_host == "h1a"
    assert signal.source_ip == "10.0.11.11"
    assert signal.target_host == "h3a"
    assert signal.target_ip == "10.0.33.31"


def test_format_probe_endpoint_uses_hostname_and_ip_symmetrically():
    from controller.monitoring.events import format_probe_endpoint

    assert format_probe_endpoint("h1a", "10.0.11.11") == "h1a (10.0.11.11)"
    assert format_probe_endpoint("h3a", "10.0.33.31") == "h3a (10.0.33.31)"
    assert format_probe_endpoint(None, "10.0.33.31") == "10.0.33.31"


def test_probe_pairs_resolve_hostnames_from_shared_config():
    from collectors.icmp.probe_publisher import (
        DEFAULT_PROBE_PAIRS,
        load_host_ips,
        parse_probe_pairs,
        resolve_probe_pairs,
    )

    host_ips = load_host_ips()

    assert parse_probe_pairs("") == list(DEFAULT_PROBE_PAIRS)
    assert parse_probe_pairs("h1a=h3a,h1b=h3b") == [("h1a", "h3a"), ("h1b", "h3b")]
    assert resolve_probe_pairs([("h1a", "h3a")], host_ips) == [
        ("h1a", "10.0.11.11", "h3a", "10.0.33.31")
    ]


def test_endpoint_config_matches_containerlab_host_addresses():
    from ipaddress import ip_interface
    from pathlib import Path

    import yaml

    from collectors.icmp.probe_publisher import load_host_ips

    repo_root = Path(__file__).resolve().parents[2]
    endpoint_config = repo_root / "network" / "endpoints.yaml"
    topology_file = repo_root / "network" / "topology.clab.yml"
    host_ips = load_host_ips(endpoint_config)
    topology = yaml.safe_load(topology_file.read_text(encoding="utf-8"))
    nodes = topology["topology"]["nodes"]

    for host, address in host_ips.items():
        node = nodes[host]
        assert node["group"] == "linux-hosts"
        assert str(ip_interface(node["env"]["HOST_CIDR"]).ip) == address


def test_normalize_interface_event_marks_down_interface():
    from controller.monitoring.events import normalize_interface_event

    signal = normalize_interface_event({
        "device": "R2",
        "interface": "eth3",
        "oper_status": "DOWN",
    })

    assert signal.source == "telemetry.interface"
    assert signal.device == "R2"
    assert signal.interface == "eth3"
    assert signal.packet_loss_pct == 100.0


def test_normalize_gnmic_interface_batch_groups_records_by_device_and_interface():
    from controller.monitoring.events import normalize_interface_events

    payload = json.dumps(
        [
            {
                "tags": {"interface_name": "Ethernet1", "source": "r1"},
                "values": {"/interfaces/interface/state/oper-status": "UP"},
            },
            {
                "tags": {"interface_name": "Ethernet1", "source": "r1"},
                "values": {
                    "/interfaces/interface/state/counters/in-errors": 2,
                    "/interfaces/interface/state/counters/out-discards": 3,
                },
            },
            {
                "tags": {"interface_name": "Ethernet2", "source": "r1"},
                "values": {"/interfaces/interface/state/counters/in-errors": 42},
            },
            {
                "tags": {"interface_name": "ethernet-1/2", "source": "r2"},
                "values": {
                    "//srl_nokia-interfaces:interface.1/oper-state": "down",
                    "//srl_nokia-interfaces:interface.1/statistics/in-error-packets": 0,
                },
            },
        ]
    )

    signals = normalize_interface_events(payload)

    assert len(signals) == 2
    eos_signal = next(signal for signal in signals if signal.device == "R1")
    srl_signal = next(signal for signal in signals if signal.device == "R2")
    assert eos_signal.interface == "Ethernet1"
    assert eos_signal.packet_loss_pct is None
    assert srl_signal.interface == "ethernet-1/2"
    assert srl_signal.packet_loss_pct == 100.0


def test_normalize_config_status_events_into_drift_and_recovery():
    from controller.monitoring.events import normalize_config_event

    drift = normalize_config_event({
        "device": "R1",
        "status": "drift",
        "config_drift": "missing OSPF cost",
    })
    clean = normalize_config_event({"device": "R1", "status": "in_sync"})
    failed = normalize_config_event({"device": "R1", "status": "error", "error": "timeout"})

    assert drift is not None
    assert clean is not None
    assert drift.source == "reconciliation"
    assert drift.config_drift == "missing OSPF cost"
    assert clean.source == "reconciliation"
    assert clean.config_drift is None
    assert failed is None


def test_interface_counters_are_not_treated_as_packet_loss():
    from controller.monitoring.events import normalize_interface_event

    signal = normalize_interface_event({
        "device": "R4",
        "interface": "eth3",
        "errors": 3,
        "discards": 7,
    })

    assert signal.packet_loss_pct is None


def test_probe_scope_does_not_infer_a_router_from_the_endpoint():
    from controller.monitoring.events import map_probe_scope

    assert map_probe_scope("h1a", "10.0.33.31") == ("end-to-end", "10.0.33.31")
