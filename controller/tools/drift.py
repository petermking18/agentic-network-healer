"""Guarded tools for configuration-drift remediation."""

import logging

from controller.reconciliation import reconcile


logger = logging.getLogger(__name__)


class DriftRemediationTools:
    """Expose one-device config checks and guarded restoration operations."""

    def __init__(self, nr) -> None:
        """Bind tool operations to the active Nornir inventory."""
        self.nr = nr
        self._active_device: str | None = None
        self._inspected_drift: dict[str, bool] = {}
        self._awaiting_verification: set[str] = set()
        self._verified: set[str] = set()

    def begin(self, device: str) -> None:
        """Reset tool state for one gatekeeper-approved device alert."""
        self._active_device = None
        self._inspected_drift.clear()
        self._awaiting_verification.clear()
        self._verified.clear()
        if device not in self.nr.inventory.hosts:
            raise ValueError(f"Unknown device in configuration-drift alert: {device}")
        self._active_device = device

    def check_config_diff(self) -> str:
        """Inspect the active device and record whether drift is actionable."""
        device = self._active_device
        if device is None:
            return "ERROR: No device scope is active."

        logger.info("agent tool started tool=check_config_diff device=%s", device)
        try:
            # uses dry-run mode
            result = reconcile(self.nr, devices=[device])[0]
        except Exception as error:
            logger.exception(
                "agent tool failed tool=check_config_diff device=%s error_type=%s",
                device,
                type(error).__name__,
            )
            return f"ERROR: Configuration check failed: {type(error).__name__}: {error}"

        if result.error:
            logger.error("agent tool failed tool=check_config_diff device=%s error=%s", device, result.error)
            return f"ERROR: Configuration check failed: {result.error}"

        has_drift = bool(result.drift)
        self._inspected_drift[device] = has_drift
        if not has_drift and device in self._awaiting_verification:
            self._awaiting_verification.remove(device)
            self._verified.add(device)
            logger.info("agent tool completed tool=check_config_diff device=%s outcome=verified", device)
            return "No configuration drift remains; post-restoration verification succeeded."
        if has_drift:
            logger.info("agent tool completed tool=check_config_diff device=%s outcome=drift_detected", device)
            return f"Configuration drift detected:\n{result.drift}"
        logger.info("agent tool completed tool=check_config_diff device=%s outcome=in_sync", device)
        return "No configuration drift detected."

    def restore_desired_config(self) -> str:
        """Restore desired state only after this alert's check found drift."""
        device = self._active_device
        if device is None:
            return "ERROR: No device scope is active."
        if self._inspected_drift.get(device) is not True:
            logger.warning("agent tool rejected tool=restore_desired_config device=%s reason=inspection_required", device)
            return "ERROR: Run check_config_diff and confirm drift before restoring."

        logger.info("agent tool started tool=restore_desired_config device=%s", device)
        try:
            result = reconcile(self.nr, devices=[device], apply=True)[0]
        except Exception as error:
            logger.exception(
                "agent tool failed tool=restore_desired_config device=%s error_type=%s",
                device,
                type(error).__name__,
            )
            return f"ERROR: Configuration restore failed: {type(error).__name__}: {error}"

        self._inspected_drift.pop(device, None)
        if result.error:
            logger.error("agent tool failed tool=restore_desired_config device=%s error=%s", device, result.error)
            return f"ERROR: Configuration restore or verification failed: {result.error}"
        if result.drift:
            logger.error("agent tool failed tool=restore_desired_config device=%s outcome=drift_remains", device)
            return f"ERROR: Configuration remains out of sync after restore:\n{result.drift}"

        self._awaiting_verification.add(device)
        logger.info("agent tool completed tool=restore_desired_config device=%s outcome=restored", device)
        return "Desired configuration restored. Run check_config_diff again for final verification."

    def is_complete(self) -> bool:
        """Report whether inspection found clean state or post-restore verification passed."""
        device = self._active_device
        if device is None:
            return False
        if device in self._verified:
            return True
        return self._inspected_drift.get(device) is False and device not in self._awaiting_verification