"""Consume normalized telemetry events from NATS."""

import asyncio
import json
import threading

import nats

from controller.monitoring.events import (
    format_probe_endpoint,
    normalize_interface_event,
    normalize_config_event,
    normalize_probe_event,
)
from controller.monitoring.gatekeeper import Gatekeeper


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
        asyncio.run(self._consume())

    async def _consume(self) -> None:
        connection = await nats.connect(self.url)
        try:
            await connection.subscribe("telemetry.probes", cb=self._probe_handler)
            await connection.subscribe("telemetry.interfaces", cb=self._interface_handler)
            await connection.subscribe("telemetry.config", cb=self._config_handler)
            await connection.flush()
            while True:
                await asyncio.sleep(1)
        finally:
            await connection.close()

    async def _probe_handler(self, message) -> None:
        """Normalize and evaluate one probe event."""
        await self._handle(normalize_probe_event(message.data))

    async def _interface_handler(self, message) -> None:
        """Normalize and evaluate one interface event."""
        await self._handle(normalize_interface_event(message.data))

    async def _config_handler(self, message) -> None:
        """Normalize and evaluate one configuration status event."""
        event = json.loads(message.data)
        if event.get("status") == "error":
            print(
                f"broker config {event.get('device', 'unknown')}: "
                f"check failed - {event.get('error', 'unknown error')}",
                flush=True,
            )
            return
        signal = normalize_config_event(event)
        if signal is not None:
            await self._handle(signal)

    async def _handle(self, signal) -> None:
        loss = f"{signal.packet_loss_pct:g}%" if signal.packet_loss_pct is not None else "n/a"
        rtt = f"{signal.rtt_ms:g}ms" if signal.rtt_ms is not None else "n/a"
        if signal.source == "probe":
            source = format_probe_endpoint(signal.source_host, signal.source_ip)
            target = format_probe_endpoint(signal.target_host, signal.target_ip or signal.interface)
            print(f"broker probe {source} -> {target}: loss={loss}, rtt={rtt}", flush=True)
        else:
            scope = f"{signal.device}/{signal.interface}" if signal.interface else signal.device
            print(f"broker {signal.source} {scope}: loss={loss}, rtt={rtt}", flush=True)
        decision = self.gatekeeper.evaluate(signal)
        if self.on_decision is not None:
            await asyncio.to_thread(self.on_decision, decision)
