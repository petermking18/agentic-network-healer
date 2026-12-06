from types import SimpleNamespace

import pytest

from controller import cli


def test_cli_runs_event_driven_controller_with_overrides(monkeypatch):
    """Start event-driven monitoring with configured thresholds and broker URL."""
    nr = SimpleNamespace(config=SimpleNamespace(runner=SimpleNamespace(options={})))
    monkeypatch.setattr(cli, "create_nornir", lambda workers: nr)
    calls = {}

    class FakeAgent:
        """Capture the model and Nornir instance used to create the agent."""

        def __init__(self, nornir, model_name):
            calls["agent_created"] = (nornir, model_name)

    class FakeTrafficAgent:
        """Capture the model and Nornir instance used for traffic engineering."""

        def __init__(self, nornir, model_name):
            calls["traffic_agent_created"] = (nornir, model_name)

    class FakeGatekeeper:
        """Capture threshold configuration passed to the gatekeeper."""

        def __init__(self, **kwargs):
            calls["thresholds"] = kwargs

    monkeypatch.setattr(cli, "DriftRemediationAgent", FakeAgent)
    monkeypatch.setattr(cli, "TrafficEngineeringAgent", FakeTrafficAgent)
    monkeypatch.setattr(cli, "Gatekeeper", FakeGatekeeper)
    monkeypatch.setattr(
        cli,
        "run_monitor",
        lambda **kwargs: calls.update(**kwargs),
    )
    monkeypatch.setattr(
        "sys.argv",
        [
            "controller",
            "--workers", "4",
            "--agent-model", "test:model",
            "--nats-url", "nats://broker:4222",
            "--cooldown", "60",
            "--loss-threshold", "3",
            "--rtt-threshold", "40",
        ],
    )

    cli.main()

    assert nr.config.runner.options["num_workers"] == 4
    assert calls["agent_created"] == (nr, "test:model")
    assert calls["traffic_agent_created"] == (nr, "test:model")
    assert calls["thresholds"] == {
        "packet_loss_threshold_pct": 3.0,
        "rtt_threshold_ms": 40.0,
        "cooldown_seconds": 60.0,
    }
    assert calls["agent"] is not None
    assert calls["traffic_agent"] is not None
    assert calls["nats_url"] == "nats://broker:4222"


def test_cli_rejects_removed_mode_flags():
    """Keep monitor and mutation modes out of the controller CLI."""
    for mode_flag in ("--apply", "--monitor", "--agent", "--telemetry", "--poll-interval", "--devices"):
        with pytest.raises(SystemExit) as error:
            cli.build_parser().parse_args([mode_flag])
        assert error.value.code == 2
