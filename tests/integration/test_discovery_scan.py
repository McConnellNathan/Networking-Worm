"""Opt-in loopback proof: a discovery infection spreads without a declared link.

Two real nodes on 127.0.0.1 share no link -- the seed has no configured peer.
The seed runs the C `scan` discovery infection, which connect-scans the one
endpoint the topology offered it as a candidate, finds the target listening, and
asks the node to infect it. The target becomes infected over a path that the
declared-link model could not express, which is the whole point of the change.
"""
import shutil
import socket
import subprocess
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.local_integration


def eventually(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def _free_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def test_discovery_infection_spreads_without_a_declared_link(tmp_path):
    from node import Node
    from infections.discovery import DiscoveryInfection

    compiler = shutil.which("cc") or shutil.which("gcc")
    if compiler is None:
        pytest.skip("no C compiler on this machine")
    source = Path(__file__).resolve().parents[2] / "infections" / "scan.c"
    binary = tmp_path / "scan"
    subprocess.run(
        [compiler, "-O2", "-Wall", "-Werror", "-o", str(binary), str(source)], check=True
    )

    seed_port, target_port = _free_port(), _free_port()
    # The target admits the seed's identity (segment-wide discovery admission),
    # but the seed holds no link to it: no --peer, nothing in its client list.
    target = Node(
        "target",
        host="127.0.0.1",
        port=target_port,
        allowed_node_ids=["seed"],
        background_interval=None,
    )
    seed = Node(
        "seed",
        host="127.0.0.1",
        port=seed_port,
        allowed_node_ids=[],
        background_interval=None,
        scan_candidates=[("127.0.0.1", target_port)],
        infection=DiscoveryInfection([str(binary)]),
    )
    try:
        target.start()
        seed.start()
        assert seed.connected_peer_ids() == []  # no declared link to anyone
        seed._infect(None)  # the seed becomes patient zero and runs discovery
        assert eventually(lambda: target.health == "infected")
        assert target.infected_by == "seed"
    finally:
        seed.close()
        target.close()
