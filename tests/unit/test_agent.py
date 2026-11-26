from types import SimpleNamespace
from typing import cast

from nornir.core import Nornir

from controller.agent import DriftRemediationAgent
from controller.monitoring.gatekeeper import HealthSignal


def test_agent_enforces_tool_order_and_eight_step_limit(monkeypatch):
    """Exercise inspect, restore, verification, and the bounded invoke config."""
    results = iter([
        SimpleNamespace(drift="OSPF cost drift", error=None, restored=False),
        SimpleNamespace(drift="", error=None, restored=True),
        SimpleNamespace(drift="", error=None, restored=False),
    ])
    calls = []

    def fake_reconcile(nr, devices, apply=False):
        """Return staged results and record whether a restore was requested."""
        calls.append((devices, apply))
        return [next(results)]

    monkeypatch.setattr("controller.tools.drift.reconcile", fake_reconcile)
    nr = cast(Nornir, SimpleNamespace(inventory=SimpleNamespace(hosts={"R2": object()})))

    class FakeAgent:
        """Simulate a valid LangChain tool trajectory without model access."""

        def invoke(self, request, config):
            """Run the expected tool sequence and return a final response."""
            assert config == {"recursion_limit": 8}
            assert "R2" in request["messages"][0]["content"]
            operations.tools.check_config_diff()
            operations.tools.restore_desired_config()
            operations.tools.check_config_diff()
            return {"messages": [SimpleNamespace(content="Restored and verified.")]}

    fake_agent = FakeAgent()
    operations = DriftRemediationAgent(nr, agent=fake_agent)
    signal = HealthSignal(
        source="reconciliation",
        device="R2",
        config_drift="OSPF cost drift",
    )

    assert operations.invoke(signal) == "Restored and verified."
    assert calls == [(["R2"], False), (["R2"], True), (["R2"], False)]


def test_agent_rejects_non_drift_alerts():
    """Reject probe alerts because this agent only handles configuration drift."""
    nr = cast(Nornir, SimpleNamespace(inventory=SimpleNamespace(hosts={"R2": object()})))
    operations = DriftRemediationAgent(nr, agent=SimpleNamespace())
    signal = HealthSignal(source="probe", device="R2", packet_loss_pct=10.0)

    try:
        operations.invoke(signal)
    except ValueError as error:
        assert "configuration-drift" in str(error)
    else:
        raise AssertionError("Expected a non-drift alert to be rejected")


def test_agent_accepts_drift_that_cleared_before_inspection(monkeypatch):
    """Treat a clean first check as complete without attempting a restore."""
    calls = []

    def fake_reconcile(nr, devices, apply=False):
        """Return the now-clean state and capture whether it was mutated."""
        calls.append((devices, apply))
        return [SimpleNamespace(drift="", error=None, restored=False)]

    monkeypatch.setattr("controller.tools.drift.reconcile", fake_reconcile)
    nr = cast(Nornir, SimpleNamespace(inventory=SimpleNamespace(hosts={"R1": object()})))

    class FakeNoopAgent:
        """Simulate the agent stopping after a clean initial inspection."""

        def invoke(self, request, config):
            """Inspect state once and report that drift has cleared."""
            operations.tools.check_config_diff()
            return {"messages": [SimpleNamespace(content="No drift remains.")]}

    operations = DriftRemediationAgent(nr, agent=FakeNoopAgent())
    signal = HealthSignal(source="reconciliation", device="R1", config_drift="stale alert")

    assert operations.invoke(signal) == "No drift remains."
    assert calls == [(["R1"], False)]