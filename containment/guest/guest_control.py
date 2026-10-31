#!/usr/bin/env python3
"""Manage and enforce guest-side containment modes for the experiment environment.

Modes:
- provisioning: Temporary build/package state. Propagation services are prohibited.
- experiment: Verified isolated state. Zero external routes/interfaces permitted.
"""

import argparse
import json
import os
import re
import shutil
import sys
from pathlib import Path

MODE_PROVISIONING = "provisioning"
MODE_EXPERIMENT = "experiment"
VALID_MODES = (MODE_PROVISIONING, MODE_EXPERIMENT)

DEFAULT_MODE_FILE = Path("/etc/containment/mode")


class ContainmentError(Exception):
    """Base exception for guest containment failures."""


class IsolationViolationError(ContainmentError):
    """Raised when an external route, interface, or invalid mode prevents experiment execution."""


def get_mode_file_path() -> Path:
    """Return the configured path to the containment mode file."""
    override = os.environ.get("CONTAINMENT_MODE_FILE")
    return Path(override) if override else DEFAULT_MODE_FILE


def get_current_mode() -> str:
    """Read the current containment mode from disk. Fail closed to provisioning."""
    mode_file = get_mode_file_path()
    try:
        if mode_file.is_file():
            content = mode_file.read_text(encoding="utf-8").strip().lower()
            if content in VALID_MODES:
                return content
    except OSError:
        pass
    return MODE_PROVISIONING


def get_default_routes(proc_route_path: str = "/proc/net/route") -> list[str]:
    """Inspect Linux routing table for default gateways (0.0.0.0/0)."""
    proc_route = Path(os.environ.get("PROC_NET_ROUTE", proc_route_path))
    default_routes = []
    if proc_route.is_file():
        try:
            for line in proc_route.read_text(encoding="utf-8").splitlines()[1:]:
                fields = line.strip().split()
                if len(fields) >= 2 and fields[1] == "00000000":
                    default_routes.append(fields[0])
        except OSError:
            pass
    return default_routes


def get_network_interfaces(sys_net_path: str = "/sys/class/net") -> list[dict]:
    """List network interfaces and classify container/loopback vs external interfaces."""
    sys_net = Path(os.environ.get("SYS_CLASS_NET", sys_net_path))
    interfaces = []
    if not sys_net.is_dir():
        return interfaces

    for entry in sys_net.iterdir():
        if not entry.is_dir() and not entry.is_symlink():
            continue
        name = entry.name
        is_loopback = name == "lo"
        is_container = bool(re.match(r"^(podman\d*|veth[a-f0-9]+|br-[a-f0-9]+|dummy\d*)$", name))
        is_external = bool(re.match(r"^(eth\d+|enp\d+s\d+|ens\d+|wlan\d+)", name))

        operstate = "unknown"
        state_file = entry / "operstate"
        if state_file.is_file():
            try:
                operstate = state_file.read_text(encoding="utf-8").strip().lower()
            except OSError:
                pass

        interfaces.append({
            "name": name,
            "is_loopback": is_loopback,
            "is_container": is_container,
            "is_external": is_external,
            "operstate": operstate,
        })
    return interfaces


def check_experiment_isolation() -> dict:
    """Verify guest is in a valid, isolated experiment state."""
    mode = get_current_mode()
    if mode != MODE_EXPERIMENT:
        raise IsolationViolationError(
            f"Containment mode is '{mode}'; experiment execution requires explicit '{MODE_EXPERIMENT}' mode."
        )

    default_routes = get_default_routes()
    if default_routes:
        raise IsolationViolationError(
            f"External default route detected on: {', '.join(default_routes)}. "
            "Experiment mode requires zero external routes."
        )

    interfaces = get_network_interfaces()
    external_active = [
        iface["name"] for iface in interfaces
        if iface["is_external"] and iface["operstate"] != "down"
    ]
    if external_active:
        raise IsolationViolationError(
            f"Active external interface(s) detected: {', '.join(external_active)}. "
            "Experiment mode requires complete external interface detachment."
        )

    return {"status": "isolated", "mode": MODE_EXPERIMENT}


def set_mode(new_mode: str) -> None:
    """Set the guest containment mode."""
    if new_mode not in VALID_MODES:
        raise ContainmentError(f"Invalid mode '{new_mode}'; must be one of {VALID_MODES}.")

    if new_mode == MODE_EXPERIMENT:
        check_experiment_isolation_precheck = check_experiment_isolation
        # Verify routes and external NICs before writing
        routes = get_default_routes()
        if routes:
            raise IsolationViolationError(f"Cannot enter experiment mode: active default route on {routes}.")
        interfaces = get_network_interfaces()
        external_active = [i["name"] for i in interfaces if i["is_external"] and i["operstate"] != "down"]
        if external_active:
            raise IsolationViolationError(f"Cannot enter experiment mode: active external interface(s) present ({external_active}).")

    mode_file = get_mode_file_path()
    mode_file.parent.mkdir(parents=True, exist_ok=True)
    mode_file.write_text(f"{new_mode}\n", encoding="utf-8")
    try:
        os.chmod(mode_file, 0o644)
    except OSError:
        pass


def get_status() -> dict:
    """Return containment and guest environment status."""
    mode = get_current_mode()
    default_routes = get_default_routes()
    interfaces = get_network_interfaces()
    is_isolated = (
        mode == MODE_EXPERIMENT
        and len(default_routes) == 0
        and not any(i["is_external"] and i["operstate"] != "down" for i in interfaces)
    )

    return {
        "mode": mode,
        "isolated": is_isolated,
        "default_routes": default_routes,
        "interfaces": [i["name"] for i in interfaces],
        "podman_installed": shutil.which("podman") is not None,
        "python_version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("get-mode", help="Print current containment mode")

    set_parser = subparsers.add_parser("set-mode", help="Set containment mode")
    set_parser.add_argument("mode", choices=VALID_MODES)

    subparsers.add_parser("check-experiment-mode", help="Fail closed if not isolated in experiment mode")
    subparsers.add_parser("status", help="Print complete containment status in JSON format")

    args = parser.parse_args(argv)

    try:
        if args.command == "get-mode":
            print(get_current_mode())
        elif args.command == "set-mode":
            set_mode(args.mode)
            print(f"Mode set to '{args.mode}'.")
        elif args.command == "check-experiment-mode":
            check_experiment_isolation()
            print("[ISOLATION OK] Verified isolated experiment mode.")
        elif args.command == "status":
            print(json.dumps(get_status(), indent=2))
        return 0
    except ContainmentError as e:
        print(f"[CONTAINMENT FAIL] {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

