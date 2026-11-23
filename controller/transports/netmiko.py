from nornir.core.exceptions import ConnectionNotOpen
from nornir.core.task import Task


class NetmikoSession:
    """Manage a Netmiko connection for one Nornir task."""

    def __init__(self, task: Task) -> None:
        """Store the task that owns the device connection."""
        self.task = task

    def __enter__(self):
        """Open and return the device session."""
        self.connection = self.task.host.get_connection(
            "netmiko",
            self.task.nornir.config,
        )
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        """Close the device session after the context exits."""
        try:
            self.task.host.close_connection("netmiko")
        except ConnectionNotOpen:
            pass

    def send_commands(self, commands: list[str], read_timeout: int = 30) -> str:
        """Send commands sequentially and join their output."""
        output = [
            self.connection.send_command_timing(
                command,
                cmd_verify=False,
                read_timeout=read_timeout,
            )
            for command in commands
        ]
        return "\n".join(output)
