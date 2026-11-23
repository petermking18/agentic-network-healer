from nornir.core.task import Task


def validate_ospf_cost(task: Task, interface: str, cost: int) -> None:
    """Validate an OSPF cost against inventory and protocol bounds."""
    interfaces = task.host.data.get("interfaces", {})
    interface_data = interfaces.get(interface)
    if not interface_data or "ospf_cost" not in interface_data:
        raise ValueError(f"Unknown routed OSPF interface: {interface}")
    if isinstance(cost, bool) or not isinstance(cost, int) or not 1 <= cost <= 65535:
        raise ValueError("OSPF cost must be an integer between 1 and 65535")