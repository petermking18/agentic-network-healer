import argparse
from contextlib import redirect_stdout
import os
import time
from pathlib import Path

from nornir import InitNornir
from nornir.core.task import MultiResult, Task
from nornir_jinja2.plugins.tasks import template_file
from nornir_netmiko.tasks import netmiko_send_config
from nornir_utils.plugins.functions import print_result


REPO_ROOT = Path(__file__).resolve().parent.parent
NETWORK_DIR = REPO_ROOT / "network"
TEMPLATES_DIR = NETWORK_DIR / "templates"
NORNIR_LOG = REPO_ROOT / "logs" / "nornir.log"


def configure_device(task: Task) -> MultiResult:
    template_name = f"{task.host.platform}-{task.host.data['role']}.j2"
    rendered = task.run(
        task=template_file,
        template=template_name,
        path=str(TEMPLATES_DIR),
    )

    config_commands = rendered.result.splitlines()
    pushed = task.run(
        task=netmiko_send_config,
        config_commands=config_commands,
        **task.host.get("netmiko_config"),
    )

    if task.host.platform == "srlinux" and any(
        message in str(pushed.result)
        for message in ("Applications have failed", "Commit failed")
    ):
        raise RuntimeError(f"srlinux commit failed on {task.host.name}")
    
    return pushed


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--workers",
        type=int,
        default=10,
        help="Number of threaded nornir workers",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Include verbose nornir output"
    )
    args = parser.parse_args()

    NORNIR_LOG.parent.mkdir(parents=True, exist_ok=True)
    NORNIR_LOG.write_text("")
    os.environ["NORNIR_LOGGING_LOG_FILE"] = str(NORNIR_LOG)

    nr = InitNornir(
        config_file=str(NETWORK_DIR / "config.yaml"),
        inventory={
            "plugin": "SimpleInventory",
            "options": {
                "host_file": str(NETWORK_DIR / "inventory" / "hosts.yaml"),
                "group_file": str(NETWORK_DIR / "inventory" / "groups.yaml"),
            },
        },
        logging={"log_file": str(NORNIR_LOG)},
    )
    nr.config.runner.options["num_workers"] = args.workers

    started = time.perf_counter()
    result = nr.run(task=configure_device)
    elapsed = time.perf_counter() - started

    with NORNIR_LOG.open("a") as log_file, redirect_stdout(log_file): print_result(result)
    if args.verbose:
        print_result(result)
    print(f"Elapsed time with {args.workers} workers: {elapsed:.3f} seconds")
    print(f"Failed: {result.failed}")
    print(f"Failed hosts: {result.failed_hosts}")


if __name__ == "__main__":
    main()