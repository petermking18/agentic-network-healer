"""Bounded LangChain agent to steer traffic around degraded links."""

from threading import Lock

from langgraph.errors import GraphRecursionError

from controller.monitoring.gatekeeper import HealthSignal
from controller.tools.traffic_engineering import TrafficEngineeringTools

MAX_TOOL_CALLS = 12
GRAPH_RECURSION_LIMIT = (2 * MAX_TOOL_CALLS) + 1


class TrafficEngineeringAgent:
    """Give the agent evidence and bounded OSPF actions for traffic incidents."""

    def __init__(self, nr, model_name: str = "openai:gpt-4o-mini", agent=None) -> None:
        """Create the bounded agent and bind its tools to the Nornir inventory."""
        self.tools = TrafficEngineeringTools(nr)
        self._invoke_lock = Lock()
        if agent is not None:
            self.agent = agent
            return

        try:
            from langchain.agents import create_agent
            from langchain.agents.middleware import ToolCallLimitMiddleware
            from langchain.chat_models import init_chat_model
            from langchain_core.tools import tool
        except ImportError as error:
            raise RuntimeError(
                "Traffic-engineering mode requires langchain and langchain-openai dependencies."
            ) from error

        self.agent = create_agent(
            model=init_chat_model(model_name),
            tools=[
                tool(self.tools.inspect_links),
                tool(self.tools.set_ospf_interface_cost),
                tool(self.tools.verify_end_to_end_path),
            ],
            middleware=[
                ToolCallLimitMiddleware(
                    run_limit=MAX_TOOL_CALLS,
                    exit_behavior="end",
                )
            ],
            system_prompt=(
                "Diagnose probe incidents using the supplied link evidence. Call "
                "inspect_links at most once, then choose evidence-supported OSPF "
                "cost changes without assuming a fixed route or device pair. Never "
                "retry a tool that returns an error; stop and explain the blocker. "
                "After changes, call verify_end_to_end_path once, then stop. Make no "
                "more than four tool calls total. Never claim success without "
                "verification; if evidence is ambiguous, make no change."
            ),
        )
        self._graph_recursion_error = GraphRecursionError

    def invoke(self, signal: HealthSignal, recovery: bool = False) -> str:
        """Ask the agent to investigate an alert or reconsider a recovered path."""
        with self._invoke_lock:
            self.tools.begin(signal, recovery=recovery)
            incident = (
                f"Probe: {signal.source_host} to {signal.target_host} ({signal.target_ip}), "
                f"loss={signal.packet_loss_pct}, RTT={signal.rtt_ms}ms."
            )
            instruction = (
                "The gatekeeper reports stable recovery. Inspect the links and decide "
                "whether temporary OSPF costs should return to inventory baseline."
                if recovery
                else "Investigate and remediate only when the evidence supports it."
            )
            try:
                response = self.agent.invoke(
                    {
                        "messages": [
                            {
                                "role": "user",
                                "content": f"{incident} {instruction}",
                            }
                        ]
                    },
                    config={"recursion_limit": GRAPH_RECURSION_LIMIT},
                )
            except Exception as error:
                if not isinstance(error, GraphRecursionError):
                    raise
                return (
                    "Traffic investigation stopped at the configured graph step limit without "
                    "confirmed remediation; no success is claimed."
                )
            messages = response.get("messages", [])
            for message in reversed(messages):
                content = getattr(message, "content", None)
                if content:
                    return str(content)
            return "Traffic-engineering investigation completed without a report."

    def on_probe(self, signal: HealthSignal) -> str | None:
        """Ask the agent to review an override after gatekeeper recovery hysteresis."""
        if self.has_overrides_for_probe(signal):
            return self.invoke(signal, recovery=True)
        return None

    def has_overrides_for_probe(self, signal: HealthSignal) -> bool:
        """Return whether the endpoint flow has persisted steering state."""
        return self.tools.has_overrides_for_probe(signal)