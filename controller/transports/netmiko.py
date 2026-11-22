from nornir.core.exceptions import ConnectionNotOpen
from nornir.core.task import Task


class NetmikoSession:
    def __init__(self, task: Task) -> None:
        self.task = task

    def __enter__(self):
        self.connection = self.task.host.get_connection(
            "netmiko",
            self.task.nornir.config,
        )
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        try:
            self.task.host.close_connection("netmiko")
        except ConnectionNotOpen:
            pass

    def send_commands(self, commands: list[str], read_timeout: int = 30) -> str:
        output = [
            self.connection.send_command_timing(
                command,
                cmd_verify=False,
                read_timeout=read_timeout,
            )
            for command in commands
        ]
        return "\n".join(output)
