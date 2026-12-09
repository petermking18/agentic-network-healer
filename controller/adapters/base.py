from abc import ABC, abstractmethod

from nornir.core.task import Result, Task


class DeviceAdapter(ABC):
    """Define vendor-neutral device operations."""

    @abstractmethod
    def check_config_diff(
        self,
        task: Task,
        rendered: str,
        overrides: dict | None = None,
    ) -> Result:
        """Return the configuration difference for a device."""
        raise NotImplementedError

    @abstractmethod
    def restore_desired_config(self, task: Task, rendered: str) -> Result:
        """Restore the rendered desired configuration."""
        raise NotImplementedError

    @abstractmethod
    def set_ospf_interface_cost(self, task: Task, interface: str, cost: int) -> Result:
        """Set the OSPF cost on a routed inventory interface."""
        raise NotImplementedError
