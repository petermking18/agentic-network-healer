from abc import ABC, abstractmethod

from nornir.core.task import Result, Task


class DeviceAdapter(ABC):
    @abstractmethod
    def check_config_diff(self, task: Task, rendered: str) -> Result:
        """Return the configuration difference for a device."""
        raise NotImplementedError

    @abstractmethod
    def restore_desired_config(self, task: Task, rendered: str) -> Result:
        """Restore the rendered desired configuration."""
        raise NotImplementedError
