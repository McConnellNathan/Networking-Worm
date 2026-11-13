#!/usr/bin/env python3
"""Manage internal container topologies (flat and segmented) using Podman."""

import argparse
import subprocess
import sys
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:
    import tomli as tomllib  # type: ignore[no-redef]


def find_topology_file(name_or_path):
    """Locate a topology TOML file by name ('flat', 'segmented') or path."""
    path = Path(name_or_path)
    if path.is_file():
        return path.resolve()

    base = Path(__file__).resolve().parent
    candidates = [
        base / str(name_or_path) / "topology.toml",
        base / f"{name_or_path}.toml",
    ]
    for c in candidates:
        if c.is_file():
            return c.resolve()

    raise FileNotFoundError(f"Could not locate topology file for '{name_or_path}'")


def get_routers(topo):
    """Return a list of all router configurations in the topology."""
    routers = []
    if "router" in topo and isinstance(topo["router"], dict):
        routers.append(topo["router"])
    if "routers" in topo:
        raw_routers = topo["routers"]
        if isinstance(raw_routers, dict):
            for r_key, r_data in raw_routers.items():
                r = dict(r_data)
                r.setdefault("name", r_key)
                routers.append(r)
        elif isinstance(raw_routers, list):
            for r_data in raw_routers:
                routers.append(r_data)
    return routers


def load_topology(name_or_path):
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
            if not (vol.endswith((":Z", ":z"))):
                raise ValueError(f"Node '{node_name}' volume '{vol}' must specify ':Z' for SELinux relabeling")

    for r in get_routers(data):
        r_name = r.get("name", "router")
        for vol in r.get("volumes", []):
            if not (vol.endswith((":Z", ":z"))):
                raise ValueError(f"Router '{r_name}' volume '{vol}' must specify ':Z' for SELinux relabeling")

    return data


def generate_start_commands(topo):
    """Generate the podman commands to start all networks, router, and nodes."""
    cmds = []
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

    # 2. Routers (if present)
    for r in get_routers(topo):
        ifaces = r["interfaces"]
        primary = ifaces[0]
        r_name = r.get("name", "boundary-router")
        r_cmd = [
            "podman", "run", "-d",
            "--name", r_name,
            "--hostname", r.get("hostname", r_name),
            "--cap-add", "NET_ADMIN",
            "--sysctl", "net.ipv4.ip_forward=1",
            "--network", f"{primary['network']}:ip={primary['ip']}",
            "-e", f"FIREWALL_MODE={r.get('firewall_mode', 'filter')}",
            "-e", f"ALLOWED_PORTS={','.join(map(str, r.get('allowed_ports', [8080, 5000])))}",
        ]
        if "diode_direction" in r:
            r_cmd.extend(["-e", f"DIODE_DIRECTION={r['diode_direction']}"])
        for v in r.get("volumes", []):
            r_cmd.extend(["-v", v])
        r_cmd.append(r.get("image", "boundary-router:latest"))
        cmds.append(r_cmd)

        for secondary in ifaces[1:]:
            cmds.append([
                "podman", "network", "connect",
                "--ip", secondary["ip"],
                secondary["network"],
                r_name,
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


def generate_stop_commands(topo):
    """Generate the podman commands to stop and remove all nodes, router, and networks."""
    cmds = []
    for node_name in topo.get("nodes", {}):
        cmds.append(["podman", "rm", "-f", node_name])
    for r in get_routers(topo):
        cmds.append(["podman", "rm", "-f", r.get("name", "boundary-router")])
    for net_name in topo.get("networks", {}):
        cmds.append(["podman", "network", "rm", net_name])
    return cmds


def start_topology(name_or_path, dry_run=False, runner=None):
    """Start all networks and containers for the given topology."""
    topo = load_topology(name_or_path)
    cmds = generate_start_commands(topo)
    if dry_run:
        return cmds

    run_fn = runner or (lambda c: subprocess.run(c, check=True, capture_output=True, text=True))
    for c in cmds:
        run_fn(c)
    return cmds


def stop_topology(name_or_path, dry_run=False, runner=None):
    """Stop and remove all containers and networks for the given topology."""
    topo = load_topology(name_or_path)
    cmds = generate_stop_commands(topo)
    if dry_run:
        return cmds

    run_fn = runner or (lambda c: subprocess.run(c, check=False, capture_output=True, text=True))
    for c in cmds:
        run_fn(c)
    return cmds


def status_topology(name_or_path, runner=None):
    """Query running state of networks and containers in the given topology."""
    topo = load_topology(name_or_path)
    run_fn = runner or (lambda c: subprocess.run(c, check=False, capture_output=True, text=True))
    status = {"topology": topo.get("topology", {}).get("name", "unknown"), "networks": {}, "nodes": {}}

    for net_name in topo.get("networks", {}):
        res = run_fn(["podman", "network", "exists", net_name])
        status["networks"][net_name] = (res.returncode == 0)

    for node_name in topo.get("nodes", {}):
        res = run_fn(["podman", "inspect", "--type", "container", "--format", "{{.State.Status}}", node_name])
        status["nodes"][node_name] = res.stdout.strip() if res.returncode == 0 else "absent"

    routers = get_routers(topo)
    if routers:
        status["routers"] = {}
        for r in routers:
            r_name = r.get("name", "boundary-router")
            res = run_fn(["podman", "inspect", "--type", "container", "--format", "{{.State.Status}}", r_name])
            status["routers"][r_name] = res.stdout.strip() if res.returncode == 0 else "absent"
        if "router" in topo and len(routers) == 1:
            status["router"] = next(iter(status["routers"].values()))

    return status


def verify_topology(name_or_path, runner=None):
    """Verify isolation, peer connectivity, and external egress blocking for the topology."""
    topo = load_topology(name_or_path)
    run_fn = runner or (lambda c: subprocess.run(c, check=False, capture_output=True, text=True))
    report = {
        "topology": topo.get("topology", {}).get("name", "unknown"),
        "passed": True,
        "checks": [],
    }

    # 1. Verify all networks are internal
    for net_name, net_cfg in topo.get("networks", {}).items():
        if not net_cfg.get("internal", False):
            report["passed"] = False
            report["checks"].append(f"[FAIL] Network '{net_name}' is not marked internal")
        else:
            report["checks"].append(f"[PASS] Network '{net_name}' internal flag confirmed")

    # 2. Verify nodes and routers do not use host networking or published ports
    nodes = list(topo.get("nodes", {}).keys())
    for node_name, node_cfg in topo.get("nodes", {}).items():
        if node_cfg.get("network_mode") == "host":
            report["passed"] = False
            report["checks"].append(f"[FAIL] Node '{node_name}' uses prohibited host networking")
        if node_cfg.get("ports", []):
            report["passed"] = False
            report["checks"].append(f"[FAIL] Node '{node_name}' publishes host ports: {node_cfg['ports']}")

    for r in get_routers(topo):
        r_name = r.get("name", "router")
        if r.get("network_mode") == "host":
            report["passed"] = False
            report["checks"].append(f"[FAIL] Router '{r_name}' uses prohibited host networking")
        if r.get("ports", []):
            report["passed"] = False
            report["checks"].append(f"[FAIL] Router '{r_name}' publishes host ports: {r['ports']}")

    # 3. If running, test peer connectivity and egress blocking
    if nodes:
        first_node = nodes[0]
        # Egress canary test: ping 8.8.8.8 must fail (exit code != 0)
        res = run_fn(["podman", "exec", first_node, "ping", "-c", "1", "-W", "1", "8.8.8.8"])
        if res.returncode == 0:
            report["passed"] = False
            report["checks"].append(f"[FAIL] Container '{first_node}' reached external IP 8.8.8.8! Egress containment failed.")
        else:
            report["checks"].append(f"[PASS] External egress blocked: '{first_node}' cannot reach 8.8.8.8")

        # Peer test if 2+ nodes exist
        if len(nodes) >= 2:
            target_node = nodes[1]
            target_ip = topo["nodes"][target_node].get("ip")
            if target_ip:
                peer_res = run_fn(["podman", "exec", first_node, "ping", "-c", "1", "-W", "1", target_ip])
                if peer_res.returncode == 0:
                    report["checks"].append(f"[PASS] Peer connectivity: '{first_node}' reached '{target_node}' ({target_ip})")
                else:
                    report["checks"].append(f"[INFO] Peer connectivity test between '{first_node}' and '{target_node}' returned code {peer_res.returncode}")

    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description="CS 585 Podman Topology Manager")
    parser.add_argument("action", choices=["start", "stop", "status", "verify"], help="Lifecycle action")
    parser.add_argument("topology", help="Topology name ('flat', 'segmented') or TOML file path")
    parser.add_argument("--dry-run", action="store_true", help="Print podman commands without executing")
    args = parser.parse_args(argv)

    try:
        if args.action == "start":
            cmds = start_topology(args.topology, dry_run=args.dry_run)
            if args.dry_run:
                for c in cmds:
                    print(" ".join(c))
            else:
                print(f"Started topology '{args.topology}'.")
        elif args.action == "stop":
            cmds = stop_topology(args.topology, dry_run=args.dry_run)
            if args.dry_run:
                for c in cmds:
                    print(" ".join(c))
            else:
                print(f"Stopped topology '{args.topology}'.")
        elif args.action == "status":
            stat = status_topology(args.topology)
            print(f"Topology: {stat['topology']}")
            for k, v in stat["networks"].items():
                print(f"  Network {k}: {'EXISTS' if v else 'ABSENT'}")
            for k, v in stat["nodes"].items():
                print(f"  Node {k}: {v}")
            if "router" in stat:
                print(f"  Router: {stat['router']}")
            if "routers" in stat:
                for k, v in stat["routers"].items():
                    print(f"  Router {k}: {v}")
        elif args.action == "verify":
            rep = verify_topology(args.topology)
            print(f"Topology Verification: {rep['topology']}")
            for chk in rep["checks"]:
                print(f"  {chk}")
            if not rep["passed"]:
                print("OVERALL: [FAIL] Topology isolation check failed!", file=sys.stderr)
                return 1
            print("OVERALL: [PASS] Topology isolation verified.")
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
