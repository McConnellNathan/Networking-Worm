"""Declarative Podman topology manager for CS 585 Network Worm experiments.

Provides simple start, stop, and status functions for internal container topologies
(flat and segmented) using rootless Podman.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
import sys
from typing import Any, Callable, Dict, List, Optional

try:
    import tomllib
except ModuleNotFoundError:
    import tomli as tomllib  # type: ignore[no-redef]


def find_topology_file(name_or_path: str | Path) -> Path:
    """Locate a topology TOML file by name ('flat', 'segmented') or path."""
    path = Path(name_or_path)
    if path.is_file():
        return path.resolve()

    base = Path(__file__).resolve().parent
    candidates = [
        base / str(name_or_path) / "topology.toml",
        base / f"{name_or_path}.toml",
        Path.cwd() / "containers" / "topologies" / str(name_or_path) / "topology.toml",
    ]
    for c in candidates:
        if c.is_file():
            return c.resolve()

    raise FileNotFoundError(f"Could not locate topology file for '{name_or_path}'")


def load_topology(name_or_path: str | Path) -> Dict[str, Any]:
    """Read and parse a topology TOML configuration."""
    path = find_topology_file(name_or_path)
    with path.open("rb") as f:
        data = tomllib.load(f)

    # Basic safety sanity-checks
    for net_name, net in data.get("networks", {}).items():
        if not net.get("internal", True):
            raise ValueError(f"Network '{net_name}' must be internal=true for containment safety")

    for node_name, node in data.get("nodes", {}).items():
        for vol in node.get("volumes", []):
            if not (vol.endswith(":Z") or vol.endswith(":z")):
                raise ValueError(f"Node '{node_name}' volume '{vol}' must specify ':Z' for SELinux relabeling")

    return data


def generate_start_commands(topo: Dict[str, Any]) -> List[List[str]]:
    """Generate the podman commands to start all networks, router, and nodes."""
    cmds: List[List[str]] = []
    exp_id = topo.get("topology", {}).get("experiment_id", "default")

    # 1. Networks
    for net_name, net in topo.get("networks", {}).items():
        cmd = ["podman", "network", "create", "--internal", "--subnet", net["subnet"]]
        if "gateway" in net:
            cmd.extend(["--gateway", net["gateway"]])
        for r in net.get("routes", []):
            cmd.extend(["--route", r])
        cmd.append(net_name)
        cmds.append(cmd)

    # 2. Router (if present)
    if "router" in topo:
        r = topo["router"]
        ifaces = r["interfaces"]
        primary = ifaces[0]
        r_cmd = [
            "podman", "run", "-d",
            "--name", r["name"],
            "--hostname", r["name"],
            "--cap-add", "NET_ADMIN",
            "--sysctl", "net.ipv4.ip_forward=1",
            "--network", f"{primary['network']}:ip={primary['ip']}",
            "-e", f"FIREWALL_MODE={r.get('firewall_mode', 'filter')}",
            "-e", f"ALLOWED_PORTS={','.join(map(str, r.get('allowed_ports', [8080, 5000])))}",
        ]
        for v in r.get("volumes", []):
            r_cmd.extend(["-v", v])
        r_cmd.append(r.get("image", "boundary-router:latest"))
        cmds.append(r_cmd)

        for secondary in ifaces[1:]:
            cmds.append([
                "podman", "network", "connect",
                "--ip", secondary["ip"],
                secondary["network"],
                r["name"],
            ])

    # 3. Nodes
    for node_name, node in topo.get("nodes", {}).items():
        n_cmd = [
            "podman", "run", "-d",
            "--name", node_name,
            "--hostname", node.get("hostname", node_name),
            "--network", node["network"],
            "--ip", node["ip"],
        ]
        env = dict(node.get("environment", {}))
        env.setdefault("NODE_NAME", node_name)
        env.setdefault("EXPERIMENT_ID", exp_id)
        for k, v in env.items():
            n_cmd.extend(["-e", f"{k}={v}"])
        for v in node.get("volumes", []):
            n_cmd.extend(["-v", v])
        n_cmd.append(node.get("image", "experiment-node:latest"))
        cmds.append(n_cmd)

    return cmds


def generate_stop_commands(topo: Dict[str, Any]) -> List[List[str]]:
    """Generate the podman commands to stop and remove all nodes, router, and networks."""
    cmds: List[List[str]] = []
    for node_name in topo.get("nodes", {}):
        cmds.append(["podman", "rm", "-f", node_name])
    if "router" in topo:
        cmds.append(["podman", "rm", "-f", topo["router"]["name"]])
    for net_name in topo.get("networks", {}):
        cmds.append(["podman", "network", "rm", net_name])
    return cmds


def start_topology(name_or_path: str | Path, dry_run: bool = False, runner: Optional[Callable] = None) -> List[List[str]]:
    """Start all networks and containers for the given topology."""
    topo = load_topology(name_or_path)
    cmds = generate_start_commands(topo)
    if dry_run:
        return cmds

    run_fn = runner or (lambda c: subprocess.run(c, check=True, capture_output=True, text=True))
    for c in cmds:
        run_fn(c)
    return cmds


def stop_topology(name_or_path: str | Path, dry_run: bool = False, runner: Optional[Callable] = None) -> List[List[str]]:
    """Stop and remove all containers and networks for the given topology."""
    topo = load_topology(name_or_path)
    cmds = generate_stop_commands(topo)
    if dry_run:
        return cmds

    run_fn = runner or (lambda c: subprocess.run(c, capture_output=True, text=True))
    for c in cmds:
        run_fn(c)
    return cmds


def status_topology(name_or_path: str | Path, runner: Optional[Callable] = None) -> Dict[str, Any]:
    """Query running state of networks and containers in the given topology."""
    topo = load_topology(name_or_path)
    run_fn = runner or (lambda c: subprocess.run(c, capture_output=True, text=True))
    status: Dict[str, Any] = {"topology": topo.get("topology", {}).get("name", "unknown"), "networks": {}, "nodes": {}}

    for net_name in topo.get("networks", {}):
        res = run_fn(["podman", "network", "exists", net_name])
        status["networks"][net_name] = (res.returncode == 0)

    for node_name in topo.get("nodes", {}):
        res = run_fn(["podman", "inspect", "--type", "container", "--format", "{{.State.Status}}", node_name])
        status["nodes"][node_name] = res.stdout.strip() if res.returncode == 0 else "absent"

    if "router" in topo:
        r_name = topo["router"]["name"]
        res = run_fn(["podman", "inspect", "--type", "container", "--format", "{{.State.Status}}", r_name])
        status["router"] = res.stdout.strip() if res.returncode == 0 else "absent"

    return status


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="CS 585 Podman Topology Manager")
    parser.add_argument("action", choices=["start", "stop", "status", "deploy", "teardown"], help="Lifecycle action")
    parser.add_argument("topology", help="Topology name ('flat', 'segmented') or TOML file path")
    parser.add_argument("--dry-run", action="store_true", help="Print podman commands without executing")
    args = parser.parse_args(argv)

    try:
        if args.action in ("start", "deploy"):
            cmds = start_topology(args.topology, dry_run=args.dry_run)
            if args.dry_run:
                for c in cmds:
                    print(" ".join(c))
            else:
                print(f"[OK] Started topology '{args.topology}'.")
        elif args.action in ("stop", "teardown"):
            cmds = stop_topology(args.topology, dry_run=args.dry_run)
            if args.dry_run:
                for c in cmds:
                    print(" ".join(c))
            else:
                print(f"[OK] Stopped topology '{args.topology}'.")
        elif args.action == "status":
            stat = status_topology(args.topology)
            print(f"Topology: {stat['topology']}")
            for k, v in stat["networks"].items():
                print(f"  Network {k}: {'EXISTS' if v else 'ABSENT'}")
            for k, v in stat["nodes"].items():
                print(f"  Node {k}: {v}")
            if "router" in stat:
                print(f"  Router: {stat['router']}")
        return 0
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
