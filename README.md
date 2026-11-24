# Agentic Network Healer

## Setup

The network device images used in the topology are:

1. `Arista cEOS:4.32.0F`: Download from the [Arista website](https://www.arista.com/en/support/software-download) and place the `.tar.xz` file in `images/`.
2. `WBITT network multitool v3.22`: Downloaded automatically by the dev container.
3. `Nokia SR Linux`: Downloaded automatically by the dev container.

## Run monitoring

Run poll-based host and configuration monitoring without applying remediation:

```bash
docker compose run --rm controller --monitor --poll-interval 30
```

To probe a specific source-target pair, repeat `--probe-pair`:

```bash
docker compose run --rm controller --monitor --probe-pair h1a 10.0.33.31
```

## Run reconciliation

Check all routers against the inventory and templates:

```bash
docker compose run --rm controller
```

Restore detected drift:

```bash
docker compose run --rm controller --apply
```

Limit reconciliation to selected devices:

```bash
docker compose run --rm controller --devices R1 R2
```

## Run tests

Run the unit test suite:

```bash
python -m pytest -q tests/unit
```

Run the live integration tests:

```bash
RUN_LIVE_INTEGRATION=1 python -m pytest -q tests/integration
```

NOTE: `RUN_LIVE_INTEGRATION=1` expects the network to be running.
