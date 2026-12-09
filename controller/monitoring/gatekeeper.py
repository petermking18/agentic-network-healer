from dataclasses import dataclass
from time import monotonic


@dataclass(frozen=True)
class HealthSignal:
    """Normalize one polling or event health observation."""

    source: str
    """Signal origin, such as "probe" or "reconciliation"."""
    device: str
    """Device identifier, such as "R1" or a host address."""
    interface: str | None = None
    """Interface or probe target, such as "Ethernet1" or "10.0.0.2"."""
    packet_loss_pct: float | None = None
    rtt_ms: float | None = None
    config_drift: str | None = None
    source_host: str | None = None
    """Originating host for probes, when distinct from the scoped device."""
    source_ip: str | None = None
    """Source host IP address for probe events."""
    target_host: str | None = None
    """Destination host name for probe events, when known."""
    target_ip: str | None = None
    """Destination IP address for probe events."""


@dataclass(frozen=True)
class GatekeeperDecision:
    """Represent a gatekeeper action and its supporting reason."""

    action: str
    """Decision outcome, such as "none", "recovery", or "invoke-agent"."""
    reason: str
    """Explanation, such as "Within thresholds" or an anomaly detail."""
    signal: HealthSignal | None = None
    """Signal that produced the decision, or None if unavailable."""


class Gatekeeper:
    """Normalize poll/event signals and determine whether action should be taken."""

    def __init__(
        self,
        packet_loss_threshold_pct: float = 5.0,
        rtt_threshold_ms: float = 50.0,
        cooldown_seconds: float = 300.0,
        recovery_samples: int = 3,
        clock=monotonic,
    ) -> None:
        """Configure health thresholds, cooldown, and clock."""
        if packet_loss_threshold_pct < 0:
            raise ValueError("Packet loss threshold cannot be negative")
        if rtt_threshold_ms < 0:
            raise ValueError("RTT threshold cannot be negative")
        if cooldown_seconds < 0:
            raise ValueError("Cooldown cannot be negative")
        if recovery_samples < 1:
            raise ValueError("Recovery sample count must be at least one")

        self.packet_loss_threshold_pct = packet_loss_threshold_pct
        self.rtt_threshold_ms = rtt_threshold_ms
        self.cooldown_seconds = cooldown_seconds
        self.recovery_samples = recovery_samples
        self.clock = clock

        self._last_alert: dict[tuple[str, ...], float] = {}
        """Most recent alert time for each incident key."""

        self._active: set[tuple[str, str, str, str]] = set()
        """Signal keys currently in an anomalous state."""

        self._healthy_samples: dict[tuple[str, str, str, str], int] = {}
        """Consecutive healthy observations for active signal keys."""

    def evaluate(self, signal: HealthSignal) -> GatekeeperDecision:
        """Evaluate a signal against thresholds and cooldown policy."""
        
        key = (
            signal.source,
            signal.device,
            signal.interface or "*",
            signal.source_host or signal.source_ip or "*",
        )

        reasons: list[str] = []
        if signal.packet_loss_pct is not None and signal.packet_loss_pct > self.packet_loss_threshold_pct:
            reasons.append(f"packet loss {signal.packet_loss_pct:g}%")
        if signal.rtt_ms is not None and signal.rtt_ms > self.rtt_threshold_ms:
            reasons.append(f"RTT {signal.rtt_ms:g}ms")
        if signal.config_drift:
            reasons.append("configuration drift")

        if not reasons:
            if key in self._active:
                healthy_samples = self._healthy_samples.get(key, 0) + 1
                if healthy_samples < self.recovery_samples:
                    self._healthy_samples[key] = healthy_samples
                    return GatekeeperDecision(
                        "none",
                        f"Recovery pending ({healthy_samples}/{self.recovery_samples})",
                        signal,
                    )

                self._active.discard(key)
                self._healthy_samples.pop(key, None)
                return GatekeeperDecision("recovery", "Anomaly cleared", signal)
            return GatekeeperDecision("none", "Within thresholds", signal)

        self._active.add(key)
        self._healthy_samples.pop(key, None)
        now = self.clock()
        alert_key = (
            (signal.source, signal.device)
            if signal.source == "probe"
            else key
        )
        last_alert = self._last_alert.get(alert_key)
        if last_alert is not None and now - last_alert < self.cooldown_seconds:
            return GatekeeperDecision("none", "Anomaly suppressed by cooldown", signal)

        self._last_alert[alert_key] = now
        return GatekeeperDecision("invoke-agent", "; ".join(reasons), signal)
