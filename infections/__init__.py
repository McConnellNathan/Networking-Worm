"""Swappable infections, chosen by name from a fixed registry.

An infection decides what a node does at the moment it becomes infected. It is
an object with one method, ``on_infected(node)``, and it may use only two
things on the node:

- ``node.connected_peer_ids()``: the linked nodes that are connected now
- ``node.send_infection(peer_id)``: send the benign infection notice to one of them

To add a Python infection, write a class with ``on_infected`` and add it to
``_REGISTRY``. To add a C infection, see ``process.py`` and ``flood.c``.
Names come from this registry only; a name is never used as an import path.
"""

from .discovery import DiscoveryInfection
from .flood import Flood
from .none import NoInfection
from .process import ProcessInfection, binary

_REGISTRY = {
    "none": NoInfection,
    "flood": Flood,
    "flood-c": lambda: ProcessInfection([binary("flood")]),
    "scan-c": lambda: DiscoveryInfection([binary("scan")]),
}
NAMES = tuple(_REGISTRY)


def load(name):
    """Return a new infection for a registered name; anything else is an error."""
    if not isinstance(name, str) or name not in _REGISTRY:
        raise ValueError(f"unknown infection {name!r}; available: {', '.join(NAMES)}")
    return _REGISTRY[name]()
