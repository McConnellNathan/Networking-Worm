"""Explicit demonstrations consume prebuilt files; they never compile received input."""

import argparse


def run_demo(node, peer_id, path, kind):
    """Transfer then explicitly execute one approved artifact through node policy."""
    acknowledgement = node.send_artifact(peer_id, path, kind)
    return node.execute_artifact(peer_id, acknowledgement.digest)


def demo_main(argv=None, *, nodes=None):
    """Send twelve explicit requests using four controller-owned, started nodes.

    Standalone shell use fails closed. A trusted controller supplies the already
    isolated, mutually authenticated nodes; the demo never provisions authority.
    The controller also owns observer start/end and node cleanup.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artifact", help="prebuilt, controller-approved artifact")
    parser.add_argument(
        "--kind", choices=("python-pyc", "linux-elf"), default="python-pyc"
    )
    args = parser.parse_args(argv)
    if (
        nodes is None
        or len(nodes) != 4
        or any(node.trusted_context is None for node in nodes)
    ):
        parser.error(
            "four verified controller-provisioned nodes are required; environment flags cannot authorize this demo"
        )
    names = {node.node_id for node in nodes}
    if len(names) != 4 or any(
        set(node.connected_peer_ids()) != names - {node.node_id} for node in nodes
    ):
        parser.error("all four nodes must already be mutually connected")
    for node in nodes:
        for peer_id in sorted(names - {node.node_id}):
            response = run_demo(node, peer_id, args.artifact, args.kind)
            print(f"{node.node_id} -> {peer_id}: {response.status}", flush=True)
            if response.status != "success":
                return 1
    return 0
