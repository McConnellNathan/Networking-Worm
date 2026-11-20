#!/usr/bin/env python3
"""Create a topology by answering questions, then write ``<name>/topology.toml``.

  python -m containers.topologies.wizard [--root DIR]

The wizard asks for the topology name, then for each network its subnet, node
count, node-name prefix and a link preset, then the experiment settings. It
prints the generated TOML and writes it only after ``validate_topology``
accepts it and you confirm.

Every network is internal and every link joins two nodes on the same network:
there are no routers in this version, and a link between networks is never
routable without one. The picker in ``make experiment`` offers this wizard as
"Create a new topology".
"""

import argparse
import ipaddress
import math
import random
import re
import sys
from dataclasses import dataclass, field
from itertools import combinations
from pathlib import Path

# Allow running this file directly: the project root is two levels up.
_PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from containers.topologies import manager  # noqa: E402
from containers.topologies.manager import (  # noqa: E402
    _NAME,
    _PRIVATE_NETWORKS,
    DEFAULT_DURATION,
    DEFAULT_IMAGE,
    OBSERVER_HOST_NUMBER,
    OBSERVER_NAME,
    tomllib,
    validate_topology,
)
from infections import NAMES as INFECTION_NAMES  # noqa: E402
from protocol import background as _background  # noqa: E402
from containers.topologies.picker import NoTopologyChosen  # noqa: E402

GATEWAY_HOST_NUMBER = 1
FIRST_NODE_HOST_NUMBER = 10
MAX_NODES_PER_NETWORK = OBSERVER_HOST_NUMBER - FIRST_NODE_HOST_NUMBER  # last node is .249
# Link presets and the hint shown beside each.
PRESETS = {
    "chain": "",
    "ring": "",
    "star": "first node is the hub",
    "mesh": "full mesh",
    "random": "each pair linked with probability p",
    "manual": "type the pairs",
}
_BARE_KEY = re.compile(r"[A-Za-z0-9_-]+")
_ESCAPES = {
    '"': '\\"', "\\": "\\\\", "\b": "\\b", "\t": "\\t", "\n": "\\n", "\f": "\\f", "\r": "\\r",
}


@dataclass
class NetworkPlan:
    """One network's answers. ``links`` are pairs of this network's node names."""

    name: str
    subnet: str
    prefix: str
    count: int
    links: list = field(default_factory=list)


@dataclass
class WizardAnswers:
    """Everything the wizard asks, as plain values.

    ``background`` is the ``[topology.background_messages]`` table to write,
    or None to leave it out so the node defaults apply.
    """

    name: str
    description: str
    networks: list
    infection: str = "none"
    initial_infected: list = field(default_factory=list)
    duration: float = DEFAULT_DURATION
    background: dict | None = None


# --- Pure helpers ----------------------------------------------------------


def suggest_subnet(used):
    """The first ``10.0.N.0/24`` (N from 1) that overlaps none of ``used``."""
    for third in range(1, 256):
        candidate = ipaddress.ip_network(f"10.0.{third}.0/24")
        if not any(candidate.overlaps(other) for other in used):
            return candidate
    raise ValueError("every 10.0.N.0/24 subnet is already used")


def assign_addresses(subnet, count):
    """Return ``(gateway, node_ips)``: the gateway on .1, nodes from .10 upwards.

    Raises ValueError unless ``count`` is between 1 and the number of nodes
    that fit below the observer's reserved host number (.250).
    """
    if not 1 <= count <= MAX_NODES_PER_NETWORK:
        raise ValueError(
            f"a network holds 1 to {MAX_NODES_PER_NETWORK} nodes "
            f"(.{FIRST_NODE_HOST_NUMBER} to .{OBSERVER_HOST_NUMBER - 1}; "
            f".{OBSERVER_HOST_NUMBER} is the observer's)"
        )
    base = subnet.network_address
    gateway = str(base + GATEWAY_HOST_NUMBER)
    return gateway, [str(base + FIRST_NODE_HOST_NUMBER + i) for i in range(count)]


def node_names(prefix, count):
    """``<prefix>-1`` to ``<prefix>-<count>``."""
    return [f"{prefix}-{number}" for number in range(1, count + 1)]


def preset_links(names, kind, rng=None, p=None):
    """Return the links a preset makes between ``names``, as ``[a, b]`` pairs.

    ``rng`` and ``p`` are used only by ``random``, which keeps each pair with
    probability ``p``. ``manual`` is not a preset: its pairs are typed in.
    """
    if kind == "chain":
        return [[a, b] for a, b in zip(names, names[1:])]
    if kind == "ring":
        links = preset_links(names, "chain")
        if len(names) > 2:
            links.append([names[-1], names[0]])
        return links
    if kind == "star":
        return [[names[0], other] for other in names[1:]]
    if kind == "mesh":
        return [[a, b] for a, b in combinations(names, 2)]
    if kind == "random":
        if rng is None or p is None or not 0 <= p <= 1:
            raise ValueError("random links need an rng and a probability p between 0 and 1")
        return [[a, b] for a, b in combinations(names, 2) if rng.random() < p]
    raise ValueError(f"unknown link preset {kind!r}")


def build_topology(answers):
    """Turn the answers into the topology dict, shaped as ``tomllib`` loads it."""
    topology = {
        "name": answers.name,
        "description": answers.description,
        "experiment_id": answers.name,
        "links": [list(link) for net in answers.networks for link in net.links],
        "infection": answers.infection,
        "initial_infected": list(answers.initial_infected),
        "duration": answers.duration,
    }
    if answers.background is not None:
        topology["background_messages"] = dict(answers.background)

    networks, nodes = {}, {}
    for net in answers.networks:
        gateway, ips = assign_addresses(ipaddress.ip_network(net.subnet), net.count)
        networks[net.name] = {"subnet": net.subnet, "gateway": gateway, "internal": True}
        for name, ip in zip(node_names(net.prefix, net.count), ips):
            nodes[name] = {
                "image": DEFAULT_IMAGE,
                "network": net.name,
                "ip": ip,
                "hostname": name,
                "volumes": [f"experiment-logs-{name}:/var/log/experiment:Z"],
                "environment": {"NODE_NAME": name, "EXPERIMENT_ID": answers.name},
            }
    return {"topology": topology, "networks": networks, "nodes": nodes}


def render_toml(data):
    """Write the topology dict as TOML in the layout of ``flat/topology.toml``."""
    unknown = set(data) - {"topology", "networks", "nodes"}
    if unknown:
        raise ValueError(f"cannot render section(s): {', '.join(sorted(unknown))}")
    topology = data.get("topology", {})
    heading = topology.get("description") or topology.get("name", "")
    lines = [f"# Topology: {_comment(heading)}"]
    lines += _table(["topology"], topology, subtables=True)
    for section in ("networks", "nodes"):
        for name, table in data.get(section, {}).items():
            lines += _table([section, name], table, subtables=False)
    return "\n".join(lines) + "\n"


def write_topology(root, name, text, overwrite=False):
    """Write ``<root>/<name>/topology.toml``. Raises FileExistsError if the folder exists."""
    folder = Path(root) / name
    if folder.exists() and not overwrite:
        raise FileExistsError(f"{folder} already exists")
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "topology.toml"
    path.write_text(text, encoding="utf-8")
    return path


# --- TOML serializer -------------------------------------------------------


def _table(path, table, subtables):
    """A ``[header]`` block. Dict values become sub-tables, or inline tables if not ``subtables``."""
    lines = ["", f"[{'.'.join(_key(part) for part in path)}]"]
    nested = []
    for key, value in table.items():
        if isinstance(value, dict) and subtables:
            nested.append((key, value))
        else:
            lines.append(f"{_key(key)} = {_value(value)}")
    for key, value in nested:
        lines += _table([*path, key], value, subtables=False)
    return lines


def _key(key):
    return key if _BARE_KEY.fullmatch(key) else _string(key)


def _value(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"cannot write non-finite number {value!r}")
        return repr(value)
    if isinstance(value, str):
        return _string(value)
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{_key(k)} = {_value(v)}" for k, v in value.items()) + " }"
    if isinstance(value, list):
        if value and all(isinstance(item, list) for item in value):
            return "[\n" + "".join(f"    {_value(item)},\n" for item in value) + "]"
        return "[" + ", ".join(_value(item) for item in value) + "]"
    raise TypeError(f"cannot write {type(value).__name__} as TOML")


def _string(text):
    """A TOML basic string: quotes, backslashes and control characters escaped."""
    out = []
    for char in text:
        if char in _ESCAPES:
            out.append(_ESCAPES[char])
        elif ord(char) < 0x20 or ord(char) == 0x7F:
            out.append(f"\\u{ord(char):04X}")
        else:
            out.append(char)
    return '"' + "".join(out) + '"'


def _comment(text):
    """One comment line: anything unprintable becomes a space."""
    return "".join(char if char.isprintable() else " " for char in text)


# --- Prompt flow -------------------------------------------------------------


def default_root():
    """The folder ``discover_topologies`` searches by default."""
    return Path(manager.__file__).resolve().parent


def run_wizard(read=input, write=print, rng=None, root=None):
    """Ask the questions, write the topology, and return its name.

    Bad answers are asked again. Raises NoTopologyChosen, having written
    nothing, when input ends, when the write is declined, or when
    ``validate_topology`` rejects the result.
    """
    root = Path(root) if root is not None else default_root()
    try:
        return _run(_Prompter(read, write), rng, root)
    except EOFError as error:
        raise NoTopologyChosen("The topology wizard was cancelled; nothing was written.") from error


class _Prompter:
    """Ask until an answer parses. A parser returns the value or raises ValueError(reason)."""

    def __init__(self, read, write):
        self.read, self.write = read, write

    def ask(self, question, parse=lambda text: text, default=None):
        prompt = f"{question} [{default}]: " if default not in (None, "") else f"{question}: "
        while True:
            answer = self.read(prompt).strip()
            if not answer and default is not None:
                answer = str(default)
            try:
                return parse(answer)
            except ValueError as error:
                self.write(f"  {error}")

    def yes(self, question, default):
        choices = "[Y/n]" if default else "[y/N]"

        def parse(text):
            if not text:
                return default
            if text.lower() in ("y", "yes"):
                return True
            if text.lower() in ("n", "no"):
                return False
            raise ValueError("Answer y or n.")

        return self.ask(f"{question} {choices}", parse)


def _run(ask, rng, root):
    name, overwrite = _ask_name(ask, root)
    description = ask.ask("Description", default="")
    count = ask.ask("Number of networks", _positive_int("number of networks"), default=1)

    networks, used_subnets, used_nodes = [], [], []
    for number in range(1, count + 1):
        net = _ask_network(ask, number, networks, used_subnets, used_nodes, rng)
        networks.append(net)

    duration = ask.ask("Duration in seconds", _positive_number("duration"), default=DEFAULT_DURATION)
    infection = ask.ask(
        f"Infection ({', '.join(INFECTION_NAMES)})", _one_of(INFECTION_NAMES, "infection"),
        default="flood" if "flood" in INFECTION_NAMES else INFECTION_NAMES[0],
    )
    initial = ask.ask("Initially infected nodes, comma-separated",
                      _node_list(used_nodes), default=used_nodes[0])
    answers = WizardAnswers(name, description, networks, infection, initial, duration,
                            _ask_background(ask))

    text = render_toml(build_topology(answers))
    try:
        validate_topology(tomllib.loads(text))
    except ValueError as error:
        raise NoTopologyChosen(f"The generated topology is invalid, so nothing was written: {error}") from error
    ask.write(text)
    if not ask.yes("Write?", default=True):
        raise NoTopologyChosen("Nothing was written.")
    write_topology(root, name, text, overwrite=overwrite)
    return name


def _ask_name(ask, root):
    """The topology (and folder) name, and whether an existing folder may be replaced."""
    while True:
        name = ask.ask("Topology name", _name("topology name"))
        if not (root / name).exists():
            return name, False
        # Only a clear yes overwrites; any other answer asks for the name again.
        answer = ask.read(f"{root / name} already exists. overwrite? [y/N]: ").strip().lower()
        if answer in ("y", "yes"):
            return name, True


def _ask_network(ask, number, earlier, used_subnets, used_nodes, rng):
    taken = {net.name for net in earlier}

    def network_name(text):
        _name("network name")(text)
        if text in taken:
            raise ValueError(f"Network '{text}' is already in this topology.")
        return text

    name = ask.ask(f"Network {number} name", network_name, default=f"net{number}")
    subnet = ask.ask(f"Network '{name}' subnet", _subnet(used_subnets),
                     default=suggest_subnet(used_subnets))
    used_subnets.append(subnet)
    count = ask.ask(f"Number of nodes on '{name}' (1-{MAX_NODES_PER_NETWORK})",
                    _node_count, default=4)

    def prefix(text):
        _name("prefix")(text)
        if text == OBSERVER_NAME:
            raise ValueError(f"'{OBSERVER_NAME}' is reserved for the observer.")
        names = node_names(text, count)
        clash = [n for n in names if n in used_nodes or n == OBSERVER_NAME]
        if clash:
            raise ValueError(f"Node '{clash[0]}' is already in this topology.")
        return text

    node_prefix = ask.ask(f"Node name prefix (nodes are <prefix>-1 to <prefix>-{count})",
                          prefix, default=name)
    names = node_names(node_prefix, count)
    used_nodes.extend(names)

    ask.write("Link presets: " + ", ".join(
        f"{key} ({hint})" if hint else key for key, hint in PRESETS.items()))
    kind = ask.ask(f"Links on '{name}'", _link_preset, default="chain")
    if kind == "manual":
        links = _ask_manual_links(ask, name, names)
    elif kind == "random":
        p = ask.ask("Link probability p (0-1)", _probability, default=0.5)
        links = preset_links(names, kind, rng=rng if rng is not None else random.Random(), p=p)
    else:
        links = preset_links(names, kind)
    return NetworkPlan(name, str(subnet), node_prefix, count, links)


def _ask_manual_links(ask, network, names):
    ask.write(f"Nodes on '{network}': {', '.join(names)}")
    links, seen = [], set()

    def pair(text):
        if not text:
            return None
        parts = [part for part in re.split(r"[\s,]+", text) if part]
        if len(parts) != 2:
            raise ValueError("Give two node names, like: a b")
        for part in parts:
            if part not in names:
                raise ValueError(f"'{part}' is not a node on '{network}'.")
        if parts[0] == parts[1]:
            raise ValueError("A node cannot link to itself.")
        if frozenset(parts) in seen:
            raise ValueError(f"{parts[0]} and {parts[1]} are already linked.")
        return parts

    while (link := ask.ask("Link (two node names, blank to finish)", pair)) is not None:
        seen.add(frozenset(link))
        links.append(link)
    return links


def _ask_background(ask):
    """The background-messages table, or None to leave the node defaults alone."""
    if not ask.yes("Background messages enabled?", default=True):
        return {"enabled": False}
    optional = _optional(_positive_number("interval"))
    low = ask.ask("Background min interval in seconds (blank for node default)", optional)

    def high_parse(text):
        value = optional(text)
        _background.check_intervals(
            _background.DEFAULT_MIN_INTERVAL if low is None else low,
            _background.DEFAULT_MAX_INTERVAL if value is None else value,
        )
        return value

    high = ask.ask("Background max interval in seconds (blank for node default)", high_parse)
    table = {key: value for key, value in (("min_interval", low), ("max_interval", high))
             if value is not None}
    return table or None


# --- Answer parsers: each returns the value or raises ValueError(reason) ---


def _name(what):
    def parse(text):
        if not _NAME.fullmatch(text):
            raise ValueError(f"A {what} starts with a letter or digit and uses only "
                             "letters, digits, '-', '_' and '.'.")
        return text
    return parse


def _number(text):
    try:
        value = int(text)
    except ValueError:
        value = float(text)  # raises ValueError for anything else
    if not math.isfinite(value):
        raise ValueError("not finite")
    return value


def _positive_number(what):
    def parse(text):
        try:
            value = _number(text)
        except ValueError:
            value = None
        if value is None or value <= 0:
            raise ValueError(f"The {what} must be a positive number of seconds.")
        return value
    return parse


def _positive_int(what):
    def parse(text):
        if not text.isdecimal() or int(text) < 1:
            raise ValueError(f"The {what} must be a whole number of at least 1.")
        return int(text)
    return parse


def _node_count(text):
    count = _positive_int("number of nodes")(text)
    if count > MAX_NODES_PER_NETWORK:
        raise ValueError(f"At most {MAX_NODES_PER_NETWORK} nodes fit below the observer's "
                         f".{OBSERVER_HOST_NUMBER}.")
    return count


def _probability(text):
    try:
        value = float(text)
    except ValueError:
        value = -1.0
    if not 0 <= value <= 1:
        raise ValueError("p must be a number from 0 to 1.")
    return value


def _link_preset(text):
    """A preset key; "full mesh" is accepted for ``mesh``, as the menu describes it."""
    return _one_of(PRESETS, "link preset")("mesh" if text.lower() == "full mesh" else text)


def _optional(parse):
    return lambda text: None if not text else parse(text)


def _one_of(choices, what):
    def parse(text):
        if text not in choices:
            raise ValueError(f"Unknown {what} '{text}'; choose one of: {', '.join(choices)}.")
        return text
    return parse


def _subnet(used):
    def parse(text):
        try:
            subnet = ipaddress.ip_network(text)
        except ValueError as error:
            raise ValueError(f"'{text}' is not a subnet like 10.0.1.0/24 ({error}).") from error
        if subnet.version != 4 or not any(subnet.subnet_of(block) for block in _PRIVATE_NETWORKS):
            raise ValueError(f"{subnet} is not a private IPv4 range "
                             "(10.0.0.0/8, 172.16.0.0/12 or 192.168.0.0/16).")
        if subnet.prefixlen > 24:
            raise ValueError(f"{subnet} is too small: use /24 or bigger so the observer "
                             f"fits on .{OBSERVER_HOST_NUMBER}.")
        for other in used:
            if subnet.overlaps(other):
                raise ValueError(f"{subnet} overlaps {other}, used earlier in this topology.")
        return subnet
    return parse


def _node_list(nodes):
    def parse(text):
        names = list(dict.fromkeys(part.strip() for part in text.split(",") if part.strip()))
        if not names:
            raise ValueError("Name at least one node.")
        for name in names:
            if name not in nodes:
                raise ValueError(f"Unknown node '{name}'.")
        return names
    return parse


def main(argv=None):
    """Run the wizard at the terminal. Returns 0 once written, 1 if nothing was."""
    parser = argparse.ArgumentParser(description="Create a topology by answering questions.")
    parser.add_argument("--root", type=Path, default=None,
                        help="Folder to write <name>/topology.toml into "
                             "(default: containers/topologies/)")
    args = parser.parse_args(argv)
    root = args.root if args.root is not None else default_root()
    try:
        name = run_wizard(input, print, random.Random(), root)
    except NoTopologyChosen as error:
        print(f"\n{error}", file=sys.stderr)
        return 1
    print(f"Wrote {root / name / 'topology.toml'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
