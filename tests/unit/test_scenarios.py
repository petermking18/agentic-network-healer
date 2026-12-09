import sys
from types import SimpleNamespace

from scripts.scenarios import induce_config_drift
from scripts.scenarios import induce_link_degradation


def test_induce_config_drift_reports_applied_change(monkeypatch, capsys):
    """Report success when the Nornir mutation task succeeds."""
    result = SimpleNamespace(failed=False, result="cost configured")
    host_results = {induce_config_drift.DEVICE: [result]}
    target = SimpleNamespace(run=lambda **kwargs: host_results)
    nornir = SimpleNamespace(filter=lambda **kwargs: target)
    monkeypatch.setattr(induce_config_drift, "create_nornir", lambda: nornir)

    assert induce_config_drift.main() == 0
    output = capsys.readouterr()
    assert "Applied config drift" in output.out
    assert output.err == ""


def test_induce_config_drift_reports_failed_change(monkeypatch, capsys):
    """Report failure when the Nornir mutation task fails."""
    result = SimpleNamespace(failed=True, result="device unavailable")
    host_results = {induce_config_drift.DEVICE: [result]}
    target = SimpleNamespace(run=lambda **kwargs: host_results)
    nornir = SimpleNamespace(filter=lambda **kwargs: target)
    monkeypatch.setattr(induce_config_drift, "create_nornir", lambda: nornir)

    assert induce_config_drift.main() == 1
    output = capsys.readouterr()
    assert "Failed to apply config drift" in output.err
    assert "device unavailable" in output.err


def test_link_degradation_targets_the_selected_interface(monkeypatch, capsys):
    """Pass the requested impairment target and parameters to Containerlab."""
    commands = []
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "induce_link_degradation",
            "--node",
            "R3",
            "--interface",
            "e1-4",
            "--loss",
            "20",
            "--delay",
            "50ms",
        ],
    )
    monkeypatch.setattr(
        induce_link_degradation.subprocess,
        "run",
        lambda command, check: commands.append((command, check)),
    )

    assert induce_link_degradation.main() == 0
    command, check = commands[0]
    assert check is True
    assert command[command.index("--node") + 1] == "R3"
    assert command[command.index("--interface") + 1] == "e1-4"
    assert command[command.index("--loss") + 1] == "20"
    assert command[command.index("--delay") + 1] == "50ms"
    assert "Applied 20% loss and 50ms delay to R3 e1-4." in capsys.readouterr().out


def test_link_degradation_clear_is_successful_when_no_impairment(monkeypatch, capsys):
    """Report success without resetting an interface that has no netem qdisc."""
    monkeypatch.setattr(
        sys,
        "argv",
        ["induce_link_degradation", "--node", "R4", "--interface", "e1-3", "--clear"],
    )
    monkeypatch.setattr(
        induce_link_degradation,
        "interface_has_netem",
        lambda node, interface: False,
    )

    def unexpected_reset(command, check):
        raise AssertionError(f"unexpected reset command: {command}")

    monkeypatch.setattr(induce_link_degradation.subprocess, "run", unexpected_reset)

    assert induce_link_degradation.main() == 0
    assert "Cleared link impairment on R4 e1-3." in capsys.readouterr().out