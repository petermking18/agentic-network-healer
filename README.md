# Agentic Network Healer

An agentic network monitoring tool that detects configuration drift and link impairments, and automatically remediates them.

## Setup

The network device images used in the topology are:

1. `Arista cEOS:4.32.0F`: Download from the [Arista website](https://www.arista.com/en/support/software-download) and place the `.tar.xz` file in `images/`.
2. `WBITT network multitool v3.22`: Downloaded automatically by the dev container.
3. `Nokia SR Linux`: Downloaded automatically by the dev container.

Configure the agent's API key in `.env`:

```bash
cp .env.example .env
```

Deploy the Containerlab topology:

```bash
clab deploy --topo network/topology.clab.yml --reconfigure
```

## Run monitoring

Poll host reachability and configuration drift without remediating:

```bash
docker compose run --rm controller --monitor --poll-interval 30
```

Probe a specific source and destination:

```bash
docker compose run --rm controller --monitor --probe-pair h1a 10.0.33.31
```

Enable agentic config-drift remediation during monitoring:

```bash
docker compose run --rm controller --monitor --agent --poll-interval 30
```

## Run reconciliation

Check all routers for drift (dry run):

```bash
docker compose run --rm controller
```

Check all routers for drift, and apply reconciliation:

```bash
docker compose run --rm controller --apply
```

Limit reconciliation to selected routers:

```bash
docker compose run --rm controller --devices R1 R2
```

## Run tests

Run unit tests:

```bash
python -m pytest -q tests/unit
```

Run live integration tests (requires a running network and `RUN_LIVE_INTEGRATION=1` in `.env`):

```bash
python -m pytest -q tests/integration
```

Run the live drift-agent integration test (requires a running network and `RUN_LIVE_AGENT_INTEGRATION=1` in `.env`):

```bash
python -m pytest -q tests/integration/test_ospf_remediation.py::test_agent_remediates_induced_config_drift
```

