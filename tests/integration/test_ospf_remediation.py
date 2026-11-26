import os
import subprocess
import time

import pytest

from controller.nornir import create_nornir
from controller.agent import DriftRemediationAgent
from controller.monitoring.gatekeeper import HealthSignal
from controller.reconciliation.runner import reconcile, set_ospf_interface_cost


pytestmark = pytest.mark.integration


def _run_container_command(container: str, *command: str) -> str:
    completed = subprocess.run(
        ["docker", "exec", container, *command],
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout


def _r1_route() -> str:
    return _run_container_command(
        "clab-network-R1",
        "Cli",
        "-c",
        "show ip route 10.0.33.0/24",
    )


def _wait_for_route(predicate, timeout: float = 30) -> str:
    deadline = time.monotonic() + timeout
    last_route = ""
    while time.monotonic() < deadline:
        last_route = _r1_route()
        if predicate(last_route):
            return last_route
        time.sleep(2)
    pytest.fail(f"Route did not converge as expected:\n{last_route}")


def _set_cost(nr, device: str, interface: str, cost: int) -> None:
    results = nr.filter(name=device).run(
        task=set_ospf_interface_cost,
        interface=interface,
        cost=cost,
    )
    result = results[device][-1]
    assert not result.failed, result.result


@pytest.mark.skipif(
    os.getenv("RUN_LIVE_INTEGRATION") != "1",
    reason="set RUN_LIVE_INTEGRATION=1 to run against Containerlab",
)
def test_ospf_cost_steers_and_restores_ecmp():
    nr = create_nornir()
    baseline = lambda route: "10.0.12.2" in route and "10.0.14.2" in route
    _wait_for_route(baseline)

    try:
        _set_cost(nr, "R2", "eth2", 1000)
        degraded_path = _wait_for_route(
            lambda route: "10.0.14.2" in route and "10.0.12.2" not in route,
        )
        assert "10.0.14.2" in degraded_path

        traceroute = _run_container_command(
            "clab-network-h1a",
            "traceroute",
            "-n",
            "-w",
            "1",
            "-q",
            "1",
            "10.0.33.31",
        )
        assert "10.0.14.2" in traceroute
    finally:
        _set_cost(nr, "R2", "eth2", 10)

    _wait_for_route(baseline)


@pytest.mark.skipif(
    os.getenv("RUN_LIVE_AGENT_INTEGRATION") != "1",
    reason="set RUN_LIVE_AGENT_INTEGRATION=1 with model credentials to run against Containerlab",
)
def test_agent_remediates_induced_config_drift():
    """Induce live SR Linux drift and verify agent restoration and final state."""
    nr = create_nornir()
    baseline = reconcile(nr, devices=["R2"])[0]
    assert baseline.error is None, baseline.error
    assert not baseline.drift, f"R2 must start in sync: {baseline.drift}"

    try:
        _set_cost(nr, "R2", "eth2", 1000)
        drift = reconcile(nr, devices=["R2"])[0]
        assert drift.error is None, drift.error
        assert drift.drift, "Changing R2 eth2's OSPF cost should create detectable drift"

        signal = HealthSignal(
            source="reconciliation",
            device="R2",
            config_drift=drift.drift,
        )
        agent = DriftRemediationAgent(
            nr,
            model_name=os.getenv("AGENT_MODEL", "openai:gpt-4o-mini"),
        )
        report = agent.invoke(signal)
        assert "without completing inspection" not in report, report

        restored = reconcile(nr, devices=["R2"])[0]
        assert restored.error is None, restored.error
        assert not restored.drift, f"R2 remains out of sync: {restored.drift}\n{report}"
    finally:
        _set_cost(nr, "R2", "eth2", 10)