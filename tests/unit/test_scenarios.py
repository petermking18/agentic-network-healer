from types import SimpleNamespace

from scripts.scenarios import induce_config_drift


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