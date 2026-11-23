from pathlib import Path

from nornir import InitNornir


REPO_ROOT = Path(__file__).resolve().parent.parent
NETWORK_DIR = REPO_ROOT / "network"


def create_nornir(workers: int = 10):
    """Create a Nornir instance from the network inventory."""
    return InitNornir(
        config_file=str(NETWORK_DIR / "config.yaml"),
        inventory={
            "plugin": "SimpleInventory",
            "options": {
                "host_file": str(NETWORK_DIR / "inventory" / "hosts.yaml"),
                "group_file": str(NETWORK_DIR / "inventory" / "groups.yaml"),
            },
        },
        logging={"enabled": False},
    )
