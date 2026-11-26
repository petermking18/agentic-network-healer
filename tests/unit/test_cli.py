from types import SimpleNamespace

import pytest

from controller import cli


def test_cli_fails_on_reconciliation_read_error(monkeypatch, capsys):
    """Report failed device reads as errors and return a nonzero exit status."""
    nr = SimpleNamespace(config=SimpleNamespace(runner=SimpleNamespace(options={})))
    monkeypatch.setattr(cli, "create_nornir", lambda workers: nr)
    monkeypatch.setattr(
        cli,
        "reconcile",
        lambda *args, **kwargs: [
            SimpleNamespace(device="R1", error="device timeout", drift="", restored=False)
        ],
    )
    monkeypatch.setattr("sys.argv", ["controller"])

    with pytest.raises(SystemExit) as error:
        cli.main()

    assert error.value.code == 1
    assert "R1: error - device timeout" in capsys.readouterr().out