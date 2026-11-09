"""Real mTLS and synthetic transfer data; artifact workers are always mocked."""
import base64
from dataclasses import replace
import json
import socket
import ssl

import pytest

pytestmark = pytest.mark.local_integration


def test_mtls_transfer_then_execution_is_explicit_and_single_use(artifact_pair):
    pair = artifact_pair
    client = pair.connect()
    ack = client.send_artifact(pair.path, 'python-pyc')
    assert ack.digest == pair.digest
    pair.launch.assert_not_called()
    assert client.ping() is None
    result = client.execute_artifact(ack.digest)
    assert result.status == 'success'
    pair.launch.assert_called_once()
    assert not pair.launch.call_args.args[0].exists()
    with pytest.raises(ValueError, match='not staged'):
        client.execute_artifact(ack.digest)
    assert client.ping().node_id == 'b'


def test_wrong_expected_certificate_identity_fails_before_transfer(artifact_pair, tls_policy):
    from protocol.client import Client
    pair = artifact_pair
    client = Client(*pair.server.address, node_id='a', trusted_context=
                    tls_policy('a', [('c', pair.server.address)], {pair.digest}))
    try:
        with pytest.raises((OSError, ValueError)):
            client.connect()
        pair.launch.assert_not_called()
    finally:
        client.close()


def test_client_certificate_cannot_claim_another_node(artifact_pair, tls_policy):
    from protocol.client import Client
    pair = artifact_pair
    policy = tls_policy('a', [('b', pair.server.address)], {pair.digest})
    # A valid CA-signed certificate for c cannot claim identity a.
    other = tls_policy('c', [('b', pair.server.address)], {pair.digest})
    client = Client(*pair.server.address, node_id='a', trusted_context=replace(policy, client_tls=other.client_tls))
    try:
        with pytest.raises((OSError, ValueError)):
            client.connect()
        pair.launch.assert_not_called()
    finally:
        client.close()


def test_plaintext_peer_cannot_enter_tls_artifact_server(artifact_pair):
    pair = artifact_pair
    with socket.create_connection(pair.server.address, timeout=2) as connection:
        connection.sendall(b'{"type":"hello","node_id":"a","version":2}\n')
        try:
            assert connection.recv(1) == b''
        except ConnectionResetError:
            pass
    pair.launch.assert_not_called()


def test_no_artifact_payload_or_path_reaches_observer_activity(artifact_pair):
    from types import SimpleNamespace
    from protocol.observer_client import ObserverReporter
    pair = artifact_pair
    reporter = ObserverReporter(SimpleNamespace(), ('127.0.0.1', 7000))
    pair.server.on_activity = reporter.activity
    client = pair.connect()
    client.on_activity = reporter.activity
    ack = client.send_artifact(pair.path, 'python-pyc')
    client.execute_artifact(ack.digest)
    reports = []
    while reporter._activity:
        reporter._send = lambda sock, report: reports.append(report)
        reporter._flush_activity(None)
    serialized = json.dumps(reports)
    assert 'SYNTHETIC_NOT_EXECUTABLE' not in serialized
    assert base64.b64encode(pair.data).decode() not in serialized
    assert str(pair.path) not in serialized
    assert 'artifact_chunk' not in serialized
    assert pair.digest[:12] in serialized
    assert 'verification' in serialized and 'execution' in serialized


@pytest.mark.parametrize('ending', ['disconnect', 'shutdown'])
def test_committed_file_is_removed_when_connection_ends(artifact_pair, monkeypatch, ending):
    import time
    import protocol.server as module
    pair = artifact_pair
    stages = []
    original = module.StagedArtifact

    def stage(offer):
        value = original(offer)
        stages.append(value)
        return value

    monkeypatch.setattr(module, 'StagedArtifact', stage)
    client = pair.connect()
    client.send_artifact(pair.path, 'python-pyc')
    assert stages[0].path.exists()
    if ending == 'disconnect':
        client.close()
    else:
        pair.server.close()
    deadline = time.monotonic() + 2
    while stages[0].path.exists() and time.monotonic() < deadline:
        time.sleep(.01)
    assert not stages[0].path.exists()
    pair.launch.assert_not_called()
