import argparse
from contextlib import redirect_stdout
import json
import os
import time
from pathlib import Path

from nornir import InitNornir
from nornir.core.task import MultiResult, Result, Task
from nornir.core.exceptions import ConnectionNotOpen
from nornir_jinja2.plugins.tasks import template_file
from nornir_netmiko.tasks import netmiko_send_config
from nornir_utils.plugins.functions import print_result


REPO_ROOT = Path(__file__).resolve().parent.parent
NETWORK_DIR = REPO_ROOT / "network"
TEMPLATES_DIR = NETWORK_DIR / "templates"
NORNIR_LOG = REPO_ROOT / "logs" / "nornir.log"
OSPF_OVERRIDES_FILE = REPO_ROOT / "state" / "ospf-cost-overrides.json"


def reset_ospf_overrides() -> None:
    """Clear traffic-engineering state before deploying the base network."""
    OSPF_OVERRIDES_FILE.parent.mkdir(parents=True, exist_ok=True)
    OSPF_OVERRIDES_FILE.write_text(
        json.dumps({}, indent=2) + "\n",
        encoding="utf-8",
    )


def send_command_sequence(
    task: Task,
    commands: list[str],
    error_patterns: list[str],
    read_timeout: int,
    retries: int,
    retry_delay: int,
) -> Result:
    last_error = None
    for attempt in range(retries + 1):
        try:
            net_connect = task.host.get_connection("netmiko", task.nornir.config)
            output = []
            for command in commands:
                output.append(
                    net_connect.send_command_timing(
                        command,
                        cmd_verify=False,
                        read_timeout=read_timeout,
                    )
                )
            result = "\n".join(output)
            matched_errors = [
                pattern for pattern in error_patterns if pattern in result.lower()
            ]
            if not matched_errors:
                return Result(host=task.host, result=result, changed=True)
            last_error = RuntimeError(
                f"Device rejected configuration on {task.host.name} "
                f"(matched {', '.join(matched_errors)}):\n{result[-2000:]}"
            )
        except Exception as error:
            last_error = error
            result = str(error)
        try:
            task.host.close_connection("netmiko")
        except ConnectionNotOpen:
            pass
        if attempt < retries:
            time.sleep(retry_delay)
    if last_error is not None:
        raise last_error
    raise RuntimeError(f"Configuration failed on {task.host.name} without an error message")


def configure_device(task: Task) -> MultiResult:
    deployment = task.host.get("deployment")
    template_name = f"{task.host.get('template_prefix')}-{task.host.data['role']}.j2"
    rendered = task.run(
        task=template_file,
        template=template_name,
        path=str(TEMPLATES_DIR),
    )

    config_commands = rendered.result.splitlines()
    if deployment["method"] == "command_sequence":
        pushed = task.run(
            task=send_command_sequence,
            commands=[
                *deployment.get("enter_commands", []),
                *config_commands,
                *deployment.get("commit_commands", []),
            ],
            error_patterns=deployment.get("error_patterns", []),
            read_timeout=deployment.get("read_timeout", 120),
            retries=deployment.get("retries", 0),
            retry_delay=deployment.get("retry_delay", 1),
        )
    elif deployment["method"] == "config_set":
        pushed = task.run(
            task=netmiko_send_config,
            config_commands=config_commands,
            **task.host.get("netmiko_config"),
        )
    else:
        raise ValueError(f"Unsupported deployment method: {deployment['method']}")

    output = str(pushed.result).lower()
    if any(message in output for message in deployment.get("error_patterns", [])):
        raise RuntimeError(f"Configuration failed on {task.host.name}")
    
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

    reset_ospf_overrides()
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