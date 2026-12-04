"""Consume normalized telemetry events from NATS."""

import asyncio
import json
import logging
import threading

import nats

from controller.monitoring.events import (
    normalize_interface_events,
    normalize_config_event,
    normalize_probe_event,
)
from controller.monitoring.gatekeeper import Gatekeeper


logger = logging.getLogger(__name__)


class NatsTelemetryConsumer:
    """Run NATS subscriptions and feed telemetry decisions to a gatekeeper."""

    def __init__(
        self,
        gatekeeper: Gatekeeper,
        url: str = "nats://127.0.0.1:4222",
        on_decision=None,
    ) -> None:
        """Configure the consumer without starting its background thread."""
        self.gatekeeper = gatekeeper
        self.url = url
        self.on_decision = on_decision
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Start the consumer daemon thread."""
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="nats-telemetry", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop is cooperative through process termination; no persistent resources are retained."""
        return

    def _run(self) -> None:
        try:
            asyncio.run(self._consume())
        except Exception:
            logger.exception("NATS telemetry consumer stopped unexpectedly")

    async def _consume(self) -> None:
        connection = await nats.connect(self.url)
        try:
            await connection.subscribe("telemetry.probes", cb=self._probe_handler)
            await connection.subscribe("telemetry.interfaces", cb=self._interface_handler)
            await connection.subscribe("telemetry.config", cb=self._config_handler)
            await connection.flush()
            logger.info("connected to NATS and subscribed to telemetry subjects url=%s", self.url)
            while True:
                await asyncio.sleep(1)
        finally:
            await connection.close()

    async def _probe_handler(self, message) -> None:
        """Normalize and evaluate one probe event."""
        await self._handle(normalize_probe_event(message.data))

    async def _interface_handler(self, message) -> None:
        """Normalize and evaluate interface events from a gNMI message."""
        for signal in normalize_interface_events(message.data):
            await self._handle(signal)

    async def _config_handler(self, message) -> None:
        """Normalize and evaluate one configuration status event."""
        event = json.loads(message.data)
        if event.get("status") == "error":
            logger.error(
                "configuration poll failed device=%s error=%s",
                event.get("device", "unknown"),
                event.get("error", "unknown error"),
            )
            return
        signal = normalize_config_event(event)
        if signal is not None:
            await self._handle(signal)

    async def _handle(self, signal) -> None:
        decision = self.gatekeeper.evaluate(signal)
        if self.on_decision is not None:
            await asyncio.to_thread(self.on_decision, decision)
