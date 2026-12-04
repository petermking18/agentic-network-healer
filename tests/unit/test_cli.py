from types import SimpleNamespace

import pytest

from controller import cli


def test_cli_runs_controller_with_overrides(monkeypatch):
    """Start polling and telemetry with configured tuning values."""
    nr = SimpleNamespace(config=SimpleNamespace(runner=SimpleNamespace(options={})))
    monkeypatch.setattr(cli, "create_nornir", lambda workers: nr)
    calls = {}

    class FakeAgent:
        """Capture the model and Nornir instance used to create the agent."""

        def __init__(self, nornir, model_name):
            calls["agent_created"] = (nornir, model_name)

    class FakeGatekeeper:
        """Capture threshold configuration passed to the gatekeeper."""

        def __init__(self, **kwargs):
            calls["thresholds"] = kwargs

    monkeypatch.setattr(cli, "DriftRemediationAgent", FakeAgent)
    monkeypatch.setattr(cli, "Gatekeeper", FakeGatekeeper)
    monkeypatch.setattr(
        cli,
        "run_monitor",
        lambda nornir, **kwargs: calls.update(nornir=nornir, **kwargs),
    )
    monkeypatch.setattr(
        "sys.argv",
        [
            "controller",
            "--devices", "R1", "R2",
            "--workers", "4",
            "--agent-model", "test:model",
            "--poll-interval", "12",
            "--nats-url", "nats://broker:4222",
            "--cooldown", "60",
            "--loss-threshold", "3",
            "--rtt-threshold", "40",
        ],
    )

    cli.main()

    assert nr.config.runner.options["num_workers"] == 4
    assert calls["agent_created"] == (nr, "test:model")
    assert calls["thresholds"] == {
        "packet_loss_threshold_pct": 3.0,
        "rtt_threshold_ms": 40.0,
        "cooldown_seconds": 60.0,
    }
    assert calls["nornir"] is nr
    assert calls["devices"] == ["R1", "R2"]
    assert calls["poll_interval"] == 12.0
    assert calls["nats_url"] == "nats://broker:4222"


def test_cli_rejects_removed_mode_flags():
    """Keep monitor and mutation modes out of the controller CLI."""
    for mode_flag in ("--apply", "--monitor", "--agent", "--telemetry"):
        with pytest.raises(SystemExit) as error:
            cli.build_parser().parse_args([mode_flag])
        assert error.value.code == 2
