from controller.monitoring.gatekeeper import Gatekeeper, HealthSignal
from controller.monitoring.probe import parse_ping_output, run_host_ping_probe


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

    monkeypatch.setattr("controller.monitoring.probe.ConnectHandler", fake_connect_handler)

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
        "controller.monitoring.probe.ConnectHandler",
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
