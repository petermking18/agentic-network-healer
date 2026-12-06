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

## Run services

Build and start the microservice stack:

```bash
docker compose up --build
```

Observe service logs:

```bash
docker compose logs -f
```

Stop the services:

```bash
docker compose down
```

## Run tests

Unit tests:

```bash
python -m pytest -q tests/unit
```

All integration tests:

```bash
python -m pytest -q tests/integration
```

Live integration tests require a running Containerlab network. Set `RUN_LIVE_INTEGRATION=1` in `.env` for reconciliation tests, and `RUN_LIVE_AGENT_INTEGRATION=1` for the live agent test.

## Run manual scenarios

After network and services are running:

1. Induce config drift:
   Sets R2's `eth2` interface's OSPF cost to `1000`. The configuration collector should report the drift and the controller should remediate it.

   ```bash
   python -m scripts.scenarios.induce_config_drift
   ```

2. Link degradation and automatic recovery:
   Start the services with the Containerlab network running, then induce loss and delay on the R2-R3 link:

   ```bash
   python -m scripts.scenarios.induce_link_degradation
   ```

   The probe collector reports degraded h1-to-h3 traffic. The controller checks both directions of R2-R3 and the R1-R4-R3 backup, raises the two R2-R3 OSPF costs only if the backup is healthy, and verifies the h1a-to-h3a path through R4. Clear the impairment when ready:

   ```bash
   python -m scripts.scenarios.induce_link_degradation --clear
   ```

   The controller periodically tests the original R2-R3 link. After three successful retests, it restores the baseline OSPF costs and verifies end-to-end traffic. Retests are one minute apart by default, so full recovery confirmation takes about two minutes after the first healthy test.
