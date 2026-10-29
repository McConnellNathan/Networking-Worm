"""Composition and lifecycle checks; networking components are replaced."""

from unittest.mock import Mock

import pytest


@pytest.fixture
def components(monkeypatch):
    """Replace node's network boundaries with fresh mocks for each test.

    Return the real node module plus its server/client doubles. ``monkeypatch``
    restores the module attributes after the test; no sockets are opened.
    """
    import node

    server = Mock(spec=["start", "close", "address"])
    server.address = ("127.0.0.1", 6000)
    client = Mock(spec=["connect", "close", "send_code"])
    client.connect.return_value = Mock(node_id="b")
    monkeypatch.setattr(node, "Server", Mock(return_value=server))
    monkeypatch.setattr(node, "Client", Mock(return_value=client))
    return node, server, client


def test_node_starts_listener_before_connecting_and_only_sends_on_request(components):
    """Startup establishes connections; explicit submission preserves source text."""
    node, server, client = components

    def connect():
        assert server.start.called
        return Mock(node_id="b")

    client.connect.side_effect = connect
    instance = node.Node(node_id="a", peers=[("127.0.0.1", 6001)])
    try:
        instance.start()
        client.send_code.assert_not_called()
        source = "print('literal source')"
        assert instance.send_code("b", source) is client.send_code.return_value
        client.send_code.assert_called_once_with(source)
    finally:
        instance.close()
    assert server.close.called
    assert client.close.called


def test_unavailable_peer_does_not_prevent_using_connected_peer(components):
    """One refused connection must be released without disabling another peer."""
    node, server, client = components
    unavailable = Mock(spec=["connect", "close", "send_code"])
    unavailable.connect.side_effect = ConnectionRefusedError("peer unavailable")
    node.Client.side_effect = [unavailable, client]
    instance = node.Node(node_id="a", peers=[("127.0.0.1", 6001), ("127.0.0.1", 6002)])
    try:
        instance.start()
        assert instance.send_code("b", "print(55)") is client.send_code.return_value
        assert unavailable.close.called
    finally:
        instance.close()
    assert server.close.called


def test_bind_failure_aborts_before_connecting(components):
    """A failed listener must clean up and propagate its original startup error."""
    node, server, client = components
    server.start.side_effect = OSError("address already in use")
    instance = node.Node(node_id="a", peers=[("127.0.0.1", 6001)])

    with pytest.raises(OSError, match="address already in use"):
        instance.start()

    client.connect.assert_not_called()
    assert server.close.called


def test_cli_defaults_to_port_6000_without_running_demo():
    """The minimal CLI starts with no peers and no requested demo work."""
    from node import parse_args

    args = parse_args(["--node-id", "a"])
    assert args.listen_port == 6000
    assert args.peer == []
    assert args.demo is None


def test_cli_accepts_repeated_peers_identity_port_and_optional_demo():
    """Check argument parsing only; parsing a demo option must not execute it."""
    from node import parse_args

    args = parse_args([
        "--node-id", "a", "--listen-port", "6002",
        "--peer", "127.0.0.1:6000", "--peer", "127.0.0.1:6001",
        "--allow-node-id", "b", "--demo", "fibonacci_10",
    ])
    assert args.node_id == "a"
    assert args.listen_port == 6002
    assert len(args.peer) == 2
    assert args.allow_node_id == ["b"]
    assert args.demo == "fibonacci_10"


@pytest.mark.parametrize("port", ["0", "65536", "invalid"])
def test_cli_rejects_invalid_listen_ports(port):
    """Invalid ports use argparse's usage-error exit code before networking begins."""
    from node import parse_args

    with pytest.raises(SystemExit) as error:
        parse_args(["--node-id", "a", "--listen-port", port])
    assert error.value.code == 2
