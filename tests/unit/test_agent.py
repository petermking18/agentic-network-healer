from types import SimpleNamespace
from typing import cast

from nornir.core import Nornir
from langgraph.errors import GraphRecursionError

from controller.agent import DriftRemediationAgent
from controller.monitoring.gatekeeper import HealthSignal
from controller.traffic_agent import TrafficEngineeringAgent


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


def test_traffic_agent_dispatches_generic_link_tools(tmp_path):
    """Give the model generic inventory evidence and cost tools."""
    nr = cast(Nornir, SimpleNamespace(inventory=SimpleNamespace(hosts={})))
    operations: TrafficEngineeringAgent

    class FakeTrafficAgent:
        """Simulate a model selecting the bounded tools."""

        def invoke(self, request, config):
            assert config == {"recursion_limit": 9}
            content = request["messages"][0]["content"]
            assert "h1a to h3a" in content
            assert operations.tools.inspect_links() == "links inspected"
            assert operations.tools.set_ospf_interface_cost("R2", "eth2", 100) == "cost set"
            return {"messages": [SimpleNamespace(content="Investigation complete.")]}

    operations = TrafficEngineeringAgent(nr, agent=FakeTrafficAgent())
    operations.tools.state_path = tmp_path / "overrides.json"
    operations.tools.inspect_links = lambda: "links inspected"
    operations.tools.set_ospf_interface_cost = lambda device, interface, cost: "cost set"
    signal = HealthSignal(
        source="probe",
        device="R1",
        packet_loss_pct=30.0,
        source_host="h1a",
        target_host="h3a",
        target_ip="10.0.33.31",
    )

    assert operations.invoke(signal) == "Investigation complete."


def test_traffic_agent_does_not_add_programmatic_fallback(tmp_path):
    """Return the model report without taking a hidden deterministic action."""
    nr = cast(Nornir, SimpleNamespace(inventory=SimpleNamespace(hosts={})))

    class IncompleteAgent:
        """Simulate a model response that stops without changing state."""

        def invoke(self, request, config):
            return {"messages": [SimpleNamespace(content="No change supported by evidence.")]}

    operations = TrafficEngineeringAgent(nr, agent=IncompleteAgent())
    operations.tools.state_path = tmp_path / "overrides.json"
    signal = HealthSignal(
        source="probe",
        device="R1",
        packet_loss_pct=30.0,
        source_host="h1a",
        target_host="h3a",
        target_ip="10.0.33.31",
    )

    assert operations.invoke(signal) == "No change supported by evidence."


def test_traffic_agent_reports_recursion_exhaustion_without_claiming_success():
    """Convert a bounded graph exhaustion into an explicit incomplete report."""
    nr = cast(Nornir, SimpleNamespace(inventory=SimpleNamespace(hosts={})))

    class ExhaustedAgent:
        """Simulate the LangGraph step budget being reached."""

        def invoke(self, request, config):
            """Raise the same exception as an exhausted LangGraph agent."""
            raise GraphRecursionError("recursion limit reached")

    operations = TrafficEngineeringAgent(nr, agent=ExhaustedAgent())
    signal = HealthSignal(
        source="probe",
        device="R1",
        packet_loss_pct=30.0,
        source_host="h1a",
        target_host="h3a",
        target_ip="10.0.33.31",
    )

    report = operations.invoke(signal)

    assert "stopped at the configured graph step limit" in report
    assert "no success is claimed" in report