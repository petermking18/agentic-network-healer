from types import SimpleNamespace

from controller.monitoring.gatekeeper import Gatekeeper, HealthSignal
from controller.monitoring.runner import run_monitor
from collectors.icmp.probe import parse_ping_output, run_host_ping_probe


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


def test_monitor_does_not_evaluate_reconciliation_errors(monkeypatch):
    """Ignore failed config reads instead of treating them as drift or recovery."""
    evaluated = []

    class RecordingGatekeeper(Gatekeeper):
        """Record health signals evaluated by the monitoring loop."""

        def evaluate(self, signal):
            """Record one signal and return a neutral decision."""
            evaluated.append(signal)
            return super().evaluate(signal)

    monkeypatch.setattr(
        "controller.reconciliation.reconcile",
        lambda *args, **kwargs: [SimpleNamespace(device="R1", drift="", error="device timeout")],
    )
    monkeypatch.setattr(
        "controller.monitoring.runner.sleep",
        lambda _: (_ for _ in ()).throw(KeyboardInterrupt()),
    )

    run_monitor(
        nr=None,
        devices=None,
        poll_interval=1,
        gatekeeper=RecordingGatekeeper(),
    )

    assert evaluated == []


def test_monitor_invokes_agent_for_actionable_config_drift(monkeypatch):
    """Pass an actionable drift signal to the optional agent exactly once."""
    invoked = []

    class RecordingAgent:
        """Record drift signals sent by the monitor."""

        def invoke(self, signal):
            """Record one signal and return a test incident summary."""
            invoked.append(signal)
            return "restored and verified"

    monkeypatch.setattr(
        "controller.reconciliation.reconcile",
        lambda *args, **kwargs: [
            SimpleNamespace(device="R1", drift="interface Ethernet2 drift", error=None)
        ],
    )
    monkeypatch.setattr(
        "controller.monitoring.runner.sleep",
        lambda _: (_ for _ in ()).throw(KeyboardInterrupt()),
    )

    run_monitor(
        nr=None,
        devices=None,
        poll_interval=1,
        gatekeeper=Gatekeeper(),
        agent=RecordingAgent(),
    )

    assert len(invoked) == 1
    assert invoked[0].device == "R1"
    assert invoked[0].config_drift == "interface Ethernet2 drift"


def test_recovery_clears_active_anomaly():
    gatekeeper = Gatekeeper()
    assert gatekeeper.evaluate(HealthSignal("probe", "h1a", packet_loss_pct=10)).action == "invoke-agent"

    decision = gatekeeper.evaluate(HealthSignal("probe", "h1a", packet_loss_pct=0))
    assert decision.action == "recovery"


def test_cooldown_suppresses_repeat_but_not_new_scope():
    now = [100.0]
    gatekeeper = Gatekeeper(cooldown_seconds=300, clock=lambda: now[0])

    first = gatekeeper.evaluate(HealthSignal("probe", "R2", "eth3", packet_loss_pct=10))
    repeat = gatekeeper.evaluate(HealthSignal("probe", "R2", "eth3", packet_loss_pct=10))
    new_scope = gatekeeper.evaluate(HealthSignal("probe", "R4", "eth3", packet_loss_pct=10))

    assert first.action == "invoke-agent"
    assert repeat.action == "none"
    assert new_scope.action == "invoke-agent"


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

    monkeypatch.setattr("collectors.icmp.probe.ConnectHandler", fake_connect_handler)

    result = run_host_ping_probe("h1a", "10.0.33.31", count=5)

    assert calls["handler"]["host"] == "clab-network-h1a"
    assert calls["handler"]["username"] == "admin"
    assert calls["command"] == "ping -c 5 -W 2 10.0.33.31"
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
        "collectors.icmp.probe.ConnectHandler",
        lambda **kwargs: FakeConnection(),
    )

    result = run_host_ping_probe("h1a", "10.0.33.31")

    assert result.packet_loss_pct == 0
    assert result.rtt_ms == 2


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
    assert signal.device == "R1"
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


def test_map_probe_scope_maps_edge_hosts():
    from controller.monitoring.events import map_probe_scope

    assert map_probe_scope("h1a", "10.0.33.31") == ("R1", "10.0.33.31")
    assert map_probe_scope("h3b", "10.0.11.12") == ("R3", "10.0.11.12")
