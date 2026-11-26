"""Langchain agent for configuration-drift remediation."""

from threading import Lock

from nornir.core import Nornir

from controller.monitoring.gatekeeper import HealthSignal
from controller.tools.drift import DriftRemediationTools


class DriftRemediationAgent:
    """Run a bounded agent against guarded, single-device drift tools."""

    def __init__(self, nr: Nornir, model_name: str = "openai:gpt-4o-mini", agent=None) -> None:
        """Create the Langchain agent and bind its tools to Nornir."""
        self.tools = DriftRemediationTools(nr)
        self._invoke_lock = Lock()
        if agent is not None:
            self.agent = agent
            return

        try:
            from langchain.agents import create_agent
            from langchain.chat_models import init_chat_model
            from langchain_core.tools import tool
        except ImportError as error:
            raise RuntimeError(
                "Agent mode requires langchain and langchain-openai dependencies."
            ) from error

        model = init_chat_model(model_name)
        self.agent = create_agent(
            model=model,
            tools=[
                tool(self.tools.check_config_diff),
                tool(self.tools.restore_desired_config),
            ],
            system_prompt=(
                "You handle configuration-drift alerts. The tools are already "
                "scoped to the device in the alert. First inspect its configuration. "
                "If inspection fails or no drift remains, stop. If drift is present, "
                "restore desired configuration, then inspect again. Report success "
                "only after the final check confirms there is no drift."
            ),
        )

    def invoke(self, signal: HealthSignal) -> str:
        """Remediate one config-drift signal with an 8 step limit."""
        if signal.source != "reconciliation" or not signal.config_drift:
            raise ValueError("The drift agent accepts configuration-drift alerts only")

        with self._invoke_lock:
            return self._invoke_scoped(signal)

    def _invoke_scoped(self, signal: HealthSignal) -> str:
        """Run one alert while holding the agent's device scoped tool state."""
        self.tools.begin(signal.device)
        response = self.agent.invoke(
            {
                "messages": [
                    {
                        "role": "user",
                        "content": (
                            f"Configuration drift alert for {signal.device}.\n"
                            f"Gatekeeper reason: {signal.config_drift}"
                        ),
                    }
                ]
            },
            config={"recursion_limit": 8},
        )

        if not self.tools.is_complete():
            return "Agent stopped without completing inspection and required verification."

        messages = response.get("messages", [])
        for message in reversed(messages):
            content = getattr(message, "content", None)
            if content:
                return str(content)
        return "Configuration drift was restored and verified."