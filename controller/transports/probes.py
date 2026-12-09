"""Run platform-specific router probes through Nornir and Netmiko."""

from nornir.core.task import Result, Task

from controller.transports.netmiko import NetmikoSession
from shared.probes import parse_ping_output


def probe_device(task: Task, target_ip: str, count: int = 5) -> Result:
    """Ping a directly connected peer using the device's native CLI syntax."""
    commands = (
        [
            "environment cli-engine type advanced",
            f"ping {target_ip} -c {count} network-instance default",
        ]
        if task.host.platform == "srlinux"
        else ["enable", f"ping {target_ip} repeat {count}"]
    )
    try:
        with NetmikoSession(task) as session:
            output = session.send_commands(commands, read_timeout=count * 4)
        result = parse_ping_output(str(output), target_ip)
    except Exception as error:
        return Result(host=task.host, result=f"{type(error).__name__}: {error}", failed=True)
    return Result(host=task.host, result=result)