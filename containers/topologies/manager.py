#!/usr/bin/env python3
"""Manage internal container topologies using Podman.

A topology describes networks, routers, nodes and the links between nodes.
Every node container runs the messaging node; one observer container sits on
every network and runs the experiment by itself.
"""

import argparse
import ipaddress
import re
import subprocess
import sys
from collections import deque
from pathlib import Path
from typing import NamedTuple

# Allow running this file as a script: the infection registry lives at the
# project root, two levels above this directory.
_PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from infections import NAMES as INFECTION_NAMES  # noqa: E402
from protocol import background as _background  # noqa: E402

OBSERVER_NAME = "observer"
OBSERVER_HOST_NUMBER = 250
OBSERVER_PORT = 7000
OBSERVER_VOLUME = "experiment-observer-db"
OBSERVER_DB = "/data/experiments.sqlite"
AGENT_DIR = "/app/agent"
DEFAULT_IMAGE = "experiment-node:latest"
DEFAULT_ROUTER_IMAGE = "boundary-router:latest"
DEFAULT_NODE_PORT = 5000
DEFAULT_ROUTER_PORTS = (8080, 5000)
DEFAULT_DURATION = 60
DEFAULT_JOIN_TIMEOUT = 60
# Where ``run`` saves container logs in the guest; containment/host/results.py
# copies this folder (the experiment user's home) out of the stopped VM disk.
LOG_DIR_NAME = "experiment-logs"
MISSING_LOGS = "missing.txt"
_PRIVATE_NETWORKS = tuple(
    ipaddress.ip_network(block)
    for block in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")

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


def _setting(topo, key, default=None):
    return topo.get("topology", {}).get(key, default)


def _positive_number(topo, key, default):
    value = _setting(topo, key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ValueError(f"[topology] {key} must be a positive number of seconds")
    return value


def get_port(topo):
    """Return the one port every node listens on."""
    port = _setting(topo, "port", DEFAULT_NODE_PORT)
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("[topology] port must be an integer between 1 and 65535")
    return port


def discovery_enabled(topo):
    """Whether nodes run a target-discovery infection that may reach any node.

    Opt-in via ``[topology] discovery = true``. When on, every node is told
    every other node as a scan candidate and admits every other node's
    identity, so an infection finds victims by address instead of by a declared
    link. Links stay as the declared, visual graph and still drive background
    messages. The router firewall modes remain the only boundary between
    segments, so whether a discovered victim is actually reachable is decided by
    routing and the firewall -- which is exactly what the experiment measures.
    """
    value = _setting(topo, "discovery", False)
    if not isinstance(value, bool):
        raise ValueError("[topology] discovery must be true or false")
    return value


def target_service(topo):
    """The service the infection targets, or None to infect any node.

    Opt-in via ``[topology] target_service``. When set, a node is infected by a
    peer only if that service is in its own ``[nodes.X] services`` list, so a
    segment of nodes that do not run it is immune -- containment by host
    heterogeneity (patching), independent of the firewall. Absent means the
    original behaviour: infection lands on any reachable, linked node.
    """
    value = _setting(topo, "target_service", None)
    if value is not None and not (isinstance(value, str) and value):
        raise ValueError("[topology] target_service must be a non-empty string")
    return value


def background_messages(topo):
    """Return the topology's background-message override, or None for node defaults.

    ``[topology.background_messages]`` may set ``enabled`` (default true),
    ``min_interval`` and ``max_interval`` in seconds. A missing interval keeps
    the node's default. The result is ``None`` when the section is absent,
    ``False`` when disabled, or a ``(min, max)`` pair.
    """
    section = _setting(topo, "background_messages")
    if section is None:
        return None
    if not isinstance(section, dict):
        raise ValueError("[topology.background_messages] must be a table")
    unknown = set(section) - {"enabled", "min_interval", "max_interval"}
    if unknown:
        raise ValueError(
            f"[topology.background_messages] has unknown setting(s): {', '.join(sorted(unknown))}"
        )
    enabled = section.get("enabled", True)
    if type(enabled) is not bool:
        raise ValueError("[topology.background_messages] enabled must be true or false")
    try:
        interval = _background.check_intervals(
            section.get("min_interval", _background.DEFAULT_MIN_INTERVAL),
            section.get("max_interval", _background.DEFAULT_MAX_INTERVAL),
        )
    except ValueError as error:
        raise ValueError(f"[topology.background_messages] {error}") from error
    return interval if enabled else False


def get_links(topo):
    """Return the declared links as (node, node) pairs.

    A link is declared once and is two-way. Two nodes without a link never
    connect to each other, in either direction.
    """
    raw = _setting(topo, "links", [])
    if not isinstance(raw, list):
        raise ValueError("[topology] links must be a list of [node, node] pairs")
    nodes = topo.get("nodes", {})
    links, seen = [], set()
    for entry in raw:
        if (
            not isinstance(entry, list)
            or len(entry) != 2
            or not all(isinstance(name, str) for name in entry)
        ):
            raise ValueError(f"link {entry!r} must be a list of two node names")
        first, second = entry
        for name in entry:
            if name not in nodes:
                raise ValueError(f"link {entry!r} names unknown node '{name}'")
        if first == second:
            raise ValueError(f"link {entry!r} connects node '{first}' to itself")
        if frozenset(entry) in seen:
            raise ValueError(f"duplicate link between '{first}' and '{second}'")
        seen.add(frozenset(entry))
        links.append((first, second))
    return links


def linked_nodes(topo, name):
    """Return the nodes linked to ``name``, in declaration order."""
    linked = []
    for first, second in get_links(topo):
        if name == first:
            linked.append(second)
        elif name == second:
            linked.append(first)
    return linked


def _router_passes(router, port):
    """Model the router firewall: can a new TCP connection to ``port`` cross both ways?"""
    mode = str(router.get("firewall_mode", "filter")).lower().strip()
    if mode == "allow":
        return True
    if mode == "filter":
        return port in router.get("allowed_ports", DEFAULT_ROUTER_PORTS)
    return False  # "diode" is one-way and "drop" passes nothing


def _connection_crossings(topo):
    """Return (from_network, to_network) pairs across which a connection can be opened.

    Open routers cross in both directions. A diode accepts new connections only
    on its first-listed interface (the one the router container starts on, which
    its firewall treats as ``eth0``), so it crosses from that network outwards.
    """
    port = get_port(topo)
    crossings = set()
    for router in get_routers(topo):
        networks = [iface["network"] for iface in router.get("interfaces", [])]
        mode = str(router.get("firewall_mode", "filter")).lower().strip()
        if _router_passes(router, port):
            crossings.update((a, b) for a in networks for b in networks if a != b)
        elif mode == "diode" and networks:
            crossings.update((networks[0], other) for other in networks[1:])
    return crossings


def can_open_connection(topo, first, second):
    """True when ``first`` can open a connection to ``second`` through the routers.

    Unlike ``link_is_routable`` this is directional: it is False across a diode
    from the protected side's far end back towards its source.
    """
    nodes = topo["nodes"]
    start, goal = nodes[first]["network"], nodes[second]["network"]
    crossings = _connection_crossings(topo)
    seen, queue = {start}, deque([start])
    while queue:
        network = queue.popleft()
        if network == goal:
            return True
        for source, target in crossings:
            if source == network and target not in seen:
                seen.add(target)
                queue.append(target)
    return False


def link_is_routable(topo, first, second):
    """True when at least one of two linked nodes can open a connection to the other.

    A link across a diode is routable: the diode's source side can dial, so
    messages flow one way. This models the router firewall modes only;
    ``where_packet_stops`` checks that the ``routes`` carry packets both ways, and
    ``validate_topology`` requires both.
    """
    return can_open_connection(topo, first, second) or can_open_connection(topo, second, first)


def _parse_routes(owner, entries, metric_allowed):
    """Return ``"subnet,next_hop"`` entries as ``(subnet, next_hop)`` pairs.

    A network's entries are Podman's ``"subnet,next_hop[,metric]"``; the metric
    is ignored and not checked here. A router's routes take no metric, since
    ``ip route replace`` with a different metric would sit beside an inherited
    route, not replace it.
    """
    if not isinstance(entries, list):
        raise ValueError(f"{owner} routes must be a list of 'subnet,next_hop' strings")
    pairs = []
    for entry in entries:
        parts = entry.split(",") if isinstance(entry, str) else []
        try:
            if not metric_allowed and len(parts) > 2:
                raise ValueError("a router route takes no metric")
            pairs.append((ipaddress.ip_network(parts[0].strip()),
                          ipaddress.ip_address(parts[1].strip())))
        except (IndexError, ValueError) as error:
            raise ValueError(f"{owner} route {entry!r} must be 'subnet,next_hop'") from error
    return pairs


def _network_routes(topo, network):
    """Return the network's ``routes`` as ``(subnet, next_hop)`` pairs."""
    return _parse_routes(f"Network '{network}'",
                         topo["networks"][network].get("routes", []), metric_allowed=True)


def router_routes(router):
    """Return the router's own ``routes`` as ``(subnet, next_hop)`` pairs.

    They take the network form without a metric. ``generate_start_commands``
    installs them once every router has all its interfaces connected.
    """
    return _parse_routes(f"Router '{router.get('name', 'router')}'",
                         router.get("routes", []), metric_allowed=False)


def _best_route(routes, destination):
    """The next hop of the most specific route matching ``destination``, or None."""
    matches = [(subnet, hop) for subnet, hop in routes if destination in subnet]
    if not matches:
        return None
    return max(matches, key=lambda match: match[0].prefixlen)[1]


def _router_at(topo, network, address):
    """The router with ``address`` on ``network``, or None."""
    for router in get_routers(topo):
        for iface in router.get("interfaces", []):
            if iface.get("network") == network and ipaddress.ip_address(iface["ip"]) == address:
                return router
    return None


def _network_holding(topo, router, address):
    """Which of the router's own networks ``address`` is on, or None."""
    for iface in router.get("interfaces", []):
        subnet = ipaddress.ip_network(topo["networks"][iface["network"]]["subnet"])
        if address in subnet:
            return iface["network"]
    return None


def where_packet_stops(topo, sender, receiver):
    """Trace a packet from node ``sender`` to node ``receiver`` over the installed routes.

    Returns None when it arrives, else where it stops and why. A node delivers
    on its own network directly and otherwise follows its network's most
    specific matching route. A router delivers to any network it sits on and
    otherwise follows its own ``routes``, hop by hop. Routes a router inherits
    from its networks are not modelled: they were written for the networks'
    nodes, and following them is what left multi-router paths one-way. Its own
    routes replace them when the topology starts. Firewall modes are not
    modelled here; ``link_is_routable`` covers them.
    """
    nodes = topo["nodes"]
    network, goal = nodes[sender]["network"], nodes[receiver]["network"]
    if network == goal:
        return None
    destination = ipaddress.ip_address(nodes[receiver]["ip"])
    next_hop = _best_route(_network_routes(topo, network), destination)
    if next_hop is None:
        return f"node '{sender}': network '{network}' has no route to {destination}"
    here, visited = f"node '{sender}'", set()
    while True:
        router = _router_at(topo, network, next_hop)
        if router is None:
            return f"{here}: next hop {next_hop} is not a router on network '{network}'"
        name = router.get("name", "router")
        if name in visited:
            return f"router '{name}': the routes loop back to it"
        visited.add(name)
        if any(iface.get("network") == goal for iface in router.get("interfaces", [])):
            return None
        next_hop = _best_route(router_routes(router), destination)
        if next_hop is None:
            return f"router '{name}': it has no route to network '{goal}'"
        network, here = _network_holding(topo, router, next_hop), f"router '{name}'"
        if network is None:
            return f"{here}: next hop {next_hop} is not on any of its networks"


def observer_interfaces(topo):
    """Return the observer's address on every network: host number 250."""
    taken = {}
    for name, node in topo.get("nodes", {}).items():
        taken[str(node.get("ip"))] = f"node '{name}'"
    for router in get_routers(topo):
        for iface in router.get("interfaces", []):
            taken[str(iface.get("ip"))] = f"router '{router.get('name', 'router')}'"
    interfaces = []
    for net_name, net in topo.get("networks", {}).items():
        subnet = ipaddress.ip_network(net["subnet"])
        if subnet.num_addresses <= OBSERVER_HOST_NUMBER + 1:
            raise ValueError(
                f"Network '{net_name}' ({subnet}) is too small for the observer "
                f"address (host number {OBSERVER_HOST_NUMBER})"
            )
        address = str(subnet.network_address + OBSERVER_HOST_NUMBER)
        if address == str(net.get("gateway")):
            taken[address] = f"the gateway of network '{net_name}'"
        if address in taken:
            raise ValueError(
                f"Address {address} is reserved for the observer but is used by {taken[address]}"
            )
        interfaces.append({"network": net_name, "ip": address})
    return interfaces


def _check_inside(owner, ip, network_name, networks):
    if network_name not in networks:
        raise ValueError(f"{owner} uses unknown network '{network_name}'")
    subnet = ipaddress.ip_network(networks[network_name]["subnet"])
    try:
        inside = ipaddress.ip_address(ip) in subnet
    except ValueError:
        inside = False
    if not inside:
        raise ValueError(f"{owner} address '{ip}' is not inside network '{network_name}' ({subnet})")


def _check_router_routes(router, networks):
    """Each router route leads to another network, via an address on one of its own."""
    by_subnet = {ipaddress.ip_network(net["subnet"]): name for name, net in networks.items()}
    own = [iface["network"] for iface in router.get("interfaces", [])]
    for (subnet, hop), entry in zip(router_routes(router), router.get("routes", [])):
        where = f"Router '{router.get('name', 'router')}' route {entry!r}"
        if subnet not in by_subnet:
            raise ValueError(f"{where}: {subnet} is not a network in this topology")
        if by_subnet[subnet] in own:
            raise ValueError(f"{where}: '{by_subnet[subnet]}' is its own network")
        if not any(hop in ipaddress.ip_network(networks[name]["subnet"]) for name in own):
            raise ValueError(f"{where}: next hop {hop} is not on any of its networks")


def validate_topology(data):
    """Reject a topology that is unsafe or cannot work. Returns ``data`` unchanged."""
    networks = data.get("networks", {})
    nodes = data.get("nodes", {})

    # Containment: every network is internal and uses a private IPv4 range.
    for net_name, net in networks.items():
        if not net.get("internal", True):
            raise ValueError(f"Network '{net_name}' must be internal=true for containment safety")
        try:
            subnet = ipaddress.ip_network(net["subnet"])
        except (KeyError, ValueError) as error:
            raise ValueError(f"Network '{net_name}' needs a valid subnet") from error
        if subnet.version != 4 or not any(subnet.subnet_of(block) for block in _PRIVATE_NETWORKS):
            raise ValueError(f"Network '{net_name}' subnet {subnet} must be a private IPv4 range")

    # Containment: no container shares the host network or publishes a port.
    members = [(f"Node '{name}'", node) for name, node in nodes.items()]
    members += [(f"Router '{r.get('name', 'router')}'", r) for r in get_routers(data)]
    for owner, config in members:
        if config.get("network_mode") == "host":
            raise ValueError(f"{owner} uses host networking, which is prohibited")
        if config.get("ports"):
            raise ValueError(f"{owner} publishes ports: {config['ports']}, which is prohibited")

    for node_name, node in nodes.items():
        if node_name == OBSERVER_NAME:
            raise ValueError(f"Node name '{OBSERVER_NAME}' is reserved for the observer")
        if not _NAME.fullmatch(node_name):
            raise ValueError(f"Node name '{node_name}' may only use letters, digits, '-', '_' and '.'")
        for vol in node.get("volumes", []):
            if not (vol.endswith((":Z", ":z"))):
                raise ValueError(f"Node '{node_name}' volume '{vol}' must specify ':Z' for SELinux relabeling")
        services = node.get("services", [])
        if not isinstance(services, list) or not all(
            isinstance(s, str) and s for s in services
        ):
            raise ValueError(f"Node '{node_name}' services must be a list of non-empty strings")
        _check_inside(f"Node '{node_name}'", node.get("ip"), node.get("network"), networks)

    for r in get_routers(data):
        r_name = r.get("name", "router")
        for vol in r.get("volumes", []):
            if not (vol.endswith((":Z", ":z"))):
                raise ValueError(f"Router '{r_name}' volume '{vol}' must specify ':Z' for SELinux relabeling")
        for iface in r.get("interfaces", []):
            _check_inside(f"Router '{r_name}'", iface.get("ip"), iface.get("network"), networks)
        _check_router_routes(r, networks)

    observer_interfaces(data)

    # Experiment settings.
    get_port(data)
    _positive_number(data, "duration", DEFAULT_DURATION)
    _positive_number(data, "join_timeout", DEFAULT_JOIN_TIMEOUT)
    background_messages(data)
    for first, second in get_links(data):
        if not link_is_routable(data, first, second):
            raise ValueError(
                f"Link between '{first}' and '{second}' is not routable: no router path "
                f"lets either node open a connection on port {get_port(data)}"
            )
        for sender, receiver in ((first, second), (second, first)):
            stop = where_packet_stops(data, sender, receiver)
            if stop:
                raise ValueError(
                    f"Link between '{first}' and '{second}' cannot carry packets "
                    f"from '{sender}' to '{receiver}': they stop at {stop}"
                )
    initial = _setting(data, "initial_infected", [])
    if not isinstance(initial, list):
        raise ValueError("[topology] initial_infected must be a list of node names")
    for name in initial:
        if name not in nodes:
            raise ValueError(f"initial_infected names unknown node '{name}'")
    infection = _setting(data, "infection", "none")
    if infection not in INFECTION_NAMES:
        raise ValueError(
            f"unknown infection '{infection}'; available: {', '.join(INFECTION_NAMES)}"
        )
    discovery_enabled(data)  # validate the opt-in flag's type
    target_service(data)  # validate the opt-in service-target flag
    return data


def load_topology(name_or_path):
    """Read, parse and validate a topology TOML configuration."""
    path = find_topology_file(name_or_path)
    with path.open("rb") as f:
        data = tomllib.load(f)
    return validate_topology(data)


class TopologyEntry(NamedTuple):
    """A discovered topology folder that passed validation. ``name`` is what ``--topology`` takes."""

    name: str
    description: str
    path: Path


class InvalidTopology(NamedTuple):
    """A topology folder whose TOML could not be read or failed validation."""

    name: str
    path: Path
    error: str


def discover_topologies(root=None):
    """Find every ``<root>/<name>/topology.toml``, sorted by name.

    Returns ``(topologies, invalid)``. A file that cannot be read or fails
    ``validate_topology`` goes in ``invalid`` with its error, never silently
    dropped, so a broken topology is reported rather than missing from a list.
    """
    base = Path(root) if root is not None else Path(__file__).resolve().parent
    topologies, invalid = [], []
    for path in sorted(base.glob("*/topology.toml")):
        name = path.parent.name
        try:
            data = load_topology(path)
        except (OSError, ValueError) as error:
            invalid.append(InvalidTopology(name, path.resolve(), str(error)))
            continue
        topologies.append(TopologyEntry(name, str(_setting(data, "description", "")), path.resolve()))
    return topologies, invalid


def _observer_commands(topo):
    """One observer on every network. It reports and controls; it never forwards."""
    first, *others = observer_interfaces(topo)
    command = [
        "podman", "run", "-d", "--pull=never",
        "--name", OBSERVER_NAME,
        "--hostname", OBSERVER_NAME,
        "--network", f"{first['network']}:ip={first['ip']}",
        "-v", f"{OBSERVER_VOLUME}:/data:Z",
        DEFAULT_IMAGE,
        "python3", f"{AGENT_DIR}/observer.py",
        "--host", "0.0.0.0",
        "--db", OBSERVER_DB,
        "--no-open-ui",
        "--auto",
        "--join-timeout", str(_setting(topo, "join_timeout", DEFAULT_JOIN_TIMEOUT)),
        "--duration", str(_setting(topo, "duration", DEFAULT_DURATION)),
    ]
    if _setting(topo, "name"):
        command.extend(["--topology", str(_setting(topo, "name"))])
    for name in topo.get("nodes", {}):
        command.extend(["--expect-node", name])
    for first_node, second_node in get_links(topo):
        command.extend(["--expect-link", f"{first_node}:{second_node}"])
    commands = [command]
    for other in others:
        commands.append([
            "podman", "network", "connect", "--ip", other["ip"], other["network"], OBSERVER_NAME,
        ])
    return commands


def _node_arguments(topo, node_name):
    """The messaging node command line: its own address, its links, its observer."""
    nodes = topo["nodes"]
    node, port = nodes[node_name], get_port(topo)
    observer_ip = next(
        iface["ip"] for iface in observer_interfaces(topo) if iface["network"] == node["network"]
    )
    arguments = [
        "python3", f"{AGENT_DIR}/node.py",
        "--node-id", node_name,
        "--host", node["ip"],
        "--listen-port", str(port),
        "--observer", f"{observer_ip}:{OBSERVER_PORT}",
        "--infection", _setting(topo, "infection", "none"),
    ]
    for linked in linked_nodes(topo, node_name):
        arguments.extend(["--peer", f"{nodes[linked]['ip']}:{port}", "--allow-node-id", linked])
    if discovery_enabled(topo):
        # Segmentation, not a declared link, is the only boundary: offer every
        # other node as a scan candidate and admit every other identity. The
        # node admits a set, so repeating a linked id here is harmless.
        for other in nodes:
            if other == node_name:
                continue
            arguments.extend([
                "--scan-candidate", f"{nodes[other]['ip']}:{port}",
                "--allow-node-id", other,
            ])
    for service in node.get("services", []):
        arguments.extend(["--service", service])
    service = target_service(topo)
    if service is not None:
        arguments.extend(["--infection-service", service])
    if node_name in _setting(topo, "initial_infected", []):
        arguments.append("--initially-infected")
    background = background_messages(topo)
    if background is False:
        arguments.append("--no-background-messages")
    elif background is not None:
        arguments.extend(["--background-interval", *(repr(value) for value in background)])
    return arguments


def generate_start_commands(topo):
    """Generate the podman commands: networks, routers, router routes, observer, then nodes."""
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
            "podman", "run", "-d", "--pull=never",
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
        r_cmd.append(r.get("image", DEFAULT_ROUTER_IMAGE))
        cmds.append(r_cmd)

        for secondary in ifaces[1:]:
            cmds.append([
                "podman", "network", "connect",
                "--ip", secondary["ip"],
                secondary["network"],
                r_name,
            ])

    # 3. Router routes, once every router has all its interfaces: a next hop
    # may be on a network the router joined second. ``replace`` overrides any
    # route for that subnet the router inherited from a network.
    for r in get_routers(topo):
        for subnet, hop in router_routes(r):
            cmds.append(["podman", "exec", r.get("name", "boundary-router"),
                         "ip", "route", "replace", str(subnet), "via", str(hop)])

    # 4. Observer (before the nodes, so they can register as soon as they start)
    if topo.get("networks"):
        cmds.extend(_observer_commands(topo))

    # 5. Nodes
    for node_name, node in topo.get("nodes", {}).items():
        n_cmd = [
            "podman", "run", "-d", "--pull=never",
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
        n_cmd.append(node.get("image", DEFAULT_IMAGE))
        n_cmd.extend(_node_arguments(topo, node_name))
        cmds.append(n_cmd)

    return cmds


def generate_stop_commands(topo):
    """Generate the podman commands to remove nodes, observer, routers and networks.

    The observer's database volume is kept: it holds the experiment results.
    """
    cmds = []
    for node_name in topo.get("nodes", {}):
        cmds.append(["podman", "rm", "-f", node_name])
    if topo.get("networks"):
        cmds.append(["podman", "rm", "-f", OBSERVER_NAME])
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


def log_containers(topo):
    """Names of every container a run starts: observer, routers, then nodes."""
    names = [OBSERVER_NAME] if topo.get("networks") else []
    names.extend(r.get("name", "boundary-router") for r in get_routers(topo))
    names.extend(topo.get("nodes", {}))
    return names


def _read_log(command):
    # One stream, in the order the container wrote it; undecodable bytes are
    # replaced so a log is always plain text.
    return subprocess.run(command, check=False, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, errors="replace")


def save_logs(topo, log_dir, runner=None):
    """Write each container's ``podman logs`` to ``<log_dir>/<name>.log``.

    A container that never started, or whose log cannot be read, is listed in
    ``<log_dir>/missing.txt`` instead of failing the collection. Returns the
    names of the missing logs.
    """
    log_dir = Path(log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    for stale in [*log_dir.glob("*.log"), log_dir / MISSING_LOGS]:
        stale.unlink(missing_ok=True)
    missing = {}
    for name in log_containers(topo):
        try:
            result = (runner or _read_log)(["podman", "logs", name])
        except (OSError, subprocess.SubprocessError) as error:
            missing[name] = str(error) or type(error).__name__
            continue
        if result.returncode != 0:
            missing[name] = (str(result.stdout or "") + str(result.stderr or "")).strip() or (
                f"podman logs exited with {result.returncode}")
            continue
        (log_dir / f"{name}.log").write_text(
            str(result.stdout or "") + str(result.stderr or ""), encoding="utf-8")
    if missing:
        lines = "".join(f"{name}: {reason.strip().splitlines()[-1]}\n" for name, reason in missing.items())
        (log_dir / MISSING_LOGS).write_text(lines, encoding="utf-8")
    return list(missing)


def _checked(command):
    return subprocess.run(command, check=True, capture_output=True, text=True)


def _unchecked(command):
    return subprocess.run(command, check=False, capture_output=True, text=True)


def run_topology(name_or_path, runner=None, log_dir=None):
    """Run one whole experiment: start, wait for the observer to finish, clean up.

    Returns the observer's exit code (0 means the experiment ran). With
    ``log_dir``, every container's log is saved there first (see
    ``save_logs``). Containers and networks are removed on every path,
    including when a step or the log collection fails.
    """
    topo = load_topology(name_or_path)
    try:
        for command in generate_start_commands(topo):
            (runner or _checked)(command)
        waited = (runner or _checked)(["podman", "wait", OBSERVER_NAME])
        try:
            return int(str(waited.stdout).strip().splitlines()[-1])
        except (ValueError, IndexError):
            return 1
    finally:
        try:
            if log_dir is not None:
                _save_logs_or_warn(topo, log_dir, runner)
        finally:
            for command in generate_stop_commands(topo):
                try:
                    (runner or _unchecked)(command)
                except (OSError, subprocess.SubprocessError) as error:
                    print(f"Cleanup command failed: {' '.join(command)}: {error}", file=sys.stderr)


def _save_logs_or_warn(topo, log_dir, runner):
    try:
        missing = save_logs(topo, log_dir, runner)
    except OSError as error:
        print(f"Could not save container logs to {log_dir}: {error}", file=sys.stderr)
        return
    if missing:
        print(f"No log for: {', '.join(missing)} (see {Path(log_dir) / MISSING_LOGS})", file=sys.stderr)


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
    parser.add_argument("action", choices=["start", "stop", "run", "status", "verify"], help="Lifecycle action")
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
        elif args.action == "run":
            if args.dry_run:
                topo = load_topology(args.topology)
                for c in (
                    generate_start_commands(topo)
                    + [["podman", "wait", OBSERVER_NAME]]
                    + [["podman", "logs", name] for name in log_containers(topo)]
                    + generate_stop_commands(topo)
                ):
                    print(" ".join(c))
                return 0
            code = run_topology(args.topology, log_dir=Path.home() / LOG_DIR_NAME)
            print(f"Experiment on topology '{args.topology}' finished with observer exit code {code}.")
            return code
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
