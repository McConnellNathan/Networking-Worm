"""Opt-in loopback proof: a service-targeted infection spares immune hosts.

Two real nodes are equally reachable from the seed. The seed's infection targets
"database"; only the node that runs it becomes infected. The other is reached
and probed over a real connection and stays healthy -- contained by what it runs,
not by the network.
"""
import time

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
    import socket
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def test_targeted_infection_spares_a_host_not_running_the_service():
    from node import Node

    seed_p, vuln_p, imm_p = _free_port(), _free_port(), _free_port()
    vulnerable = Node("vuln", host="127.0.0.1", port=vuln_p,
                      allowed_node_ids=["seed"], services=["database"],
                      background_interval=None)
    immune = Node("immune", host="127.0.0.1", port=imm_p,
                  allowed_node_ids=["seed"], services=["web"],
                  background_interval=None)
    seed = Node("seed", host="127.0.0.1", port=seed_p,
                allowed_node_ids=[], background_interval=None,
                infection_service="database",
                scan_candidates=[("127.0.0.1", vuln_p), ("127.0.0.1", imm_p)])
    try:
        vulnerable.start()
        immune.start()
        seed.start()
        # The seed dials both over real connections, carrying service=database.
        assert seed.infect_endpoint("127.0.0.1", vuln_p) == "vuln"
        assert seed.infect_endpoint("127.0.0.1", imm_p) == "immune"
        assert eventually(lambda: vulnerable.health == "infected")
        assert vulnerable.infected_by == "seed"
        # The immune host completed the handshake but never changed health.
        time.sleep(0.2)
        assert immune.health == "healthy"
    finally:
        seed.close()
        vulnerable.close()
        immune.close()
