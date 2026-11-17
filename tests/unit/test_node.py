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
    client = Mock(spec=["connect", "close", "execute_artifact"])
    client.connect.return_value = Mock(node_id="b")
    monkeypatch.setattr(node, "Server", Mock(return_value=server))
    monkeypatch.setattr(node, "Client", Mock(return_value=client))
    return node, server, client


def test_node_starts_listener_before_connecting_and_only_sends_on_request(components):
    """Startup establishes connections; explicit submission preserves digest."""
    node, server, client = components

    def connect():
        assert server.start.called
        return Mock(node_id="b")

    client.connect.side_effect = connect
    instance = node.Node(node_id="a", peers=[("127.0.0.1", 6001)])
    try:
        instance.start()
        client.execute_artifact.assert_not_called()
        source = "a" * 64
        assert instance.execute_artifact("b", source) is client.execute_artifact.return_value
        client.execute_artifact.assert_called_once_with(source)
    finally:
        instance.close()
    assert server.close.called
    assert client.close.called


def test_unavailable_peer_does_not_prevent_using_connected_peer(components):
    """One refused connection must be released without disabling another peer."""
    node, server, client = components
    unavailable = Mock(spec=["connect", "close", "execute_artifact"])
    unavailable.connect.side_effect = ConnectionRefusedError("peer unavailable")
    node.Client.side_effect = [unavailable, client]
    instance = node.Node(node_id="a", peers=[("127.0.0.1", 6001), ("127.0.0.1", 6002)])
    try:
        instance.start()
        assert instance.execute_artifact("b", "a" * 64) is client.execute_artifact.return_value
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


@pytest.mark.parametrize('options', [
    {'node_id': ''}, {'node_id': 'a', 'host': '0.0.0.0'},
    {'node_id': 'a', 'peers': [('192.0.2.1', 6001)]},
    {'node_id': 'a', 'peers': [('127.0.0.1', 0)]},
    {'node_id': 'a', 'peers': [('127.0.0.1', 6001)] * 2},
    {'node_id': 'a', 'peers': [('127.0.0.1', 6000)]},
])
def test_node_rejects_invalid_configuration_before_networking(components, options):
    node, _, _ = components
    with pytest.raises(ValueError):
        node.Node(**options)
    node.Server.assert_not_called()
    node.Client.assert_not_called()


@pytest.mark.parametrize('peer_id', ['a', 'b'])
def test_self_or_duplicate_peer_identity_is_closed_and_reported(components, peer_id):
    node, _, first = components
    second = Mock(spec=['connect', 'close', 'execute_artifact'])
    second.connect.return_value = Mock(node_id=peer_id)
    node.Client.side_effect = [first, second]
    instance = node.Node('a', peers=[('127.0.0.1', 6001), ('127.0.0.1', 6002)])
    try:
        instance.start()
        assert second.close.called
        assert ('127.0.0.1', 6002) in instance.peer_errors
        instance.execute_artifact('b', 'a' * 64)
        first.execute_artifact.assert_called_once_with('a' * 64)
    finally:
        instance.close()


@pytest.mark.parametrize('demo', [None, 'hello.pyc', 'hello.elf'])
def test_cli_demo_transfers_then_explicitly_executes_once_per_peer(monkeypatch, capsys, demo):
    import node
    instance = Mock()
    instance.clients = {'b': Mock(), 'c': Mock()}
    instance.send_artifact.return_value = Mock(digest='a' * 64)
    instance.execute_artifact.return_value = Mock(status='success', error=None)
    monkeypatch.setattr(node, 'Node', Mock(return_value=instance))
    # End the interactive wait immediately without opening sockets.
    monkeypatch.setattr(node, 'wait_for_shutdown', Mock())
    args = ['--node-id', 'a']
    if demo:
        args += ['--demo', demo]
    assert node.main(args, trusted_context=object()) == 0
    instance.start.assert_called_once()
    instance.close.assert_called_once()
    if demo:
        assert instance.execute_artifact.call_args_list == [
            (('b', 'a' * 64),), (('c', 'a' * 64),),
        ]
        assert instance.send_artifact.call_args_list == [
            (('b', demo, 'python-pyc'),), (('c', demo, 'python-pyc'),),
        ]
        assert 'b: success' in capsys.readouterr().out
    else:
        instance.execute_artifact.assert_not_called()


def test_cli_installs_shutdown_handlers_before_startup(monkeypatch):
    import signal
    import node
    installed = {}

    def install(signum, handler):
        previous = installed.get(signum, signal.SIG_DFL)
        installed[signum] = handler
        return previous

    instance = Mock()
    instance.clients = {}

    def startup():
        assert callable(installed.get(signal.SIGTERM)), 'startup has no SIGTERM cleanup handler'
        installed[signal.SIGTERM](signal.SIGTERM, None)

    instance.start.side_effect = startup
    monkeypatch.setattr(node.signal, 'signal', install)
    monkeypatch.setattr(node, 'Node', Mock(return_value=instance))
    monkeypatch.setattr(node, 'wait_for_shutdown', Mock())
    assert node.main(['--node-id', 'a']) == 0
    instance.close.assert_called_once()
    assert installed[signal.SIGTERM] == signal.SIG_DFL


def test_close_during_start_releases_pending_peer_and_prevents_publication(components):
    """A late HelloAck cannot resurrect a peer or continue startup after close."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    node, server, client = components
    entered, release, transport_open = Event(), Event(), Event()

    def connect():
        entered.set()
        assert release.wait(2)
        transport_open.set()
        return Mock(node_id='b')

    client.connect.side_effect = connect
    client.close.side_effect = transport_open.clear
    instance = node.Node('a', peers=[('127.0.0.1', 6001), ('127.0.0.1', 6002)])
    instance._reporter = Mock()
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            startup = pool.submit(instance.start)
            assert entered.wait(2)
            try:
                instance.close()
                assert client.close.called, 'close did not release the pending peer'
            finally:
                release.set()
            startup.result(timeout=2)
        assert instance.clients == {}
        assert not transport_open.is_set(), 'late handshake left its transport open'
        assert node.Client.call_count == 1, 'startup continued after shutdown'
        instance._reporter.start.assert_not_called()
        instance.close()
        server.close.assert_called_once()
    finally:
        release.set()
        instance.close()


def test_cli_demo_cannot_be_enabled_by_environment(monkeypatch):
    import node
    monkeypatch.setenv('ISOLATION_VERIFIED', '1')
    constructor = Mock()
    monkeypatch.setattr(node, 'Node', constructor)
    assert node.main(['--node-id', 'a', '--demo', 'hello.pyc']) == 1
    constructor.assert_not_called()


def test_node_explicit_transfer_and_execution_delegate_separately(components):
    node, _, client = components
    client.send_artifact = Mock()
    instance = node.Node('a', peers=[('127.0.0.1', 6001)])
    try:
        instance.start()
        instance.send_artifact('b', 'prebuilt.pyc', 'python-pyc')
        client.send_artifact.assert_called_once_with('prebuilt.pyc', 'python-pyc')
        client.execute_artifact.assert_not_called()
        instance.execute_artifact('b', 'a' * 64)
        client.execute_artifact.assert_called_once_with('a' * 64)
    finally:
        instance.close()


def test_cli_accepts_topology_addresses_given_on_the_command_line():
    """--host, --peer and --observer may name private addresses; nothing else may."""
    from node import parse_args
    from protocol.validation import endpoint

    args = parse_args([
        "--node-id", "node-a", "--host", "10.0.1.10", "--listen-port", "5000",
        "--peer", "10.0.1.11:5000", "--observer", "10.0.1.250:7000",
    ])
    assert args.host == "10.0.1.10"
    assert args.peer == [("10.0.1.11", 5000)]
    assert args.observer == ("10.0.1.250", 7000)
    with pytest.raises(ValueError):
        endpoint("10.0.1.12", 5000)


@pytest.mark.parametrize("argv", [
    ["--peer", "8.8.8.8:5000"],
    ["--host", "example.com"],
    ["--observer", "192.0.2.1:7000"],
    ["--host", "10.0.1.10", "--listen-port", "5000", "--peer", "10.0.1.10:5000"],
])
def test_cli_rejects_public_addresses_and_self_connection_on_any_host(argv):
    from node import parse_args

    with pytest.raises(SystemExit) as error:
        parse_args(["--node-id", "a", *argv])
    assert error.value.code == 2


def test_cli_passes_host_to_node(monkeypatch):
    import node

    created = Mock()
    created.stop_requested.is_set.return_value = True
    factory = Mock(return_value=created)
    monkeypatch.setattr(node, "Node", factory)
    assert node.main(["--node-id", "a", "--host", "10.0.1.10"]) == 0
    assert factory.call_args.kwargs["host"] == "10.0.1.10"


def test_monitor_redials_a_configured_peer_that_was_not_up_at_startup(components):
    """Containers start one after another, so the first dial often comes too early."""
    import time
    node, _, _ = components
    down = Mock(spec=["connect", "close", "ping"])
    down.connect.side_effect = ConnectionRefusedError("not listening yet")
    up = Mock(spec=["connect", "close", "ping"])
    up.connect.return_value = Mock(node_id="b")
    node.Client.side_effect = [down, up]
    instance = node.Node(node_id="a", peers=[("127.0.0.1", 6001)])
    instance._peer_interval = 0.01
    try:
        instance.start()
        deadline = time.monotonic() + 2
        while instance.connected_peer_ids() != ["b"] and time.monotonic() < deadline:
            time.sleep(0.01)
        assert instance.connected_peer_ids() == ["b"]
        time.sleep(0.05)
        assert node.Client.call_count == 2, "a connected peer must not be redialled"
    finally:
        instance.close()
