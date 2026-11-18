"""Artifact protocol checks use synthetic bytes and mocked execution only."""
import io
import hashlib
import importlib.util
import ssl
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.fixture
def policy():
    from protocol.artifacts import PeerIdentity, RuntimeSpec, TrustedRunContext

    client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.verify_mode = ssl.CERT_REQUIRED
    return TrustedRunContext('security-run', 'a', (PeerIdentity('b', '127.0.0.1', 6001),),
        frozenset({hashlib.sha256(b'synthetic').hexdigest()}),
        RuntimeSpec('f' * 64, sys.executable, sys.version, importlib.util.MAGIC_NUMBER,
                    62, 2, 1, '/lib64/ld-linux-x86-64.so.2'), client, server)


def test_unversioned_handshake_is_rejected():
    from protocol.framing import ProtocolError, read_message

    with pytest.raises(ProtocolError, match='version'):
        read_message(io.BytesIO(b'{"type":"hello","node_id":"a"}\n'))


def test_payload_cannot_enter_observer_queue():
    from protocol.observer_client import ObserverReporter

    reporter = ObserverReporter(SimpleNamespace(), ('127.0.0.1', 7000))
    with pytest.raises(ValueError):
        reporter.activity({'event': 'received', 'kind': 'artifact',
                           'payload': 'COMPILED_FILE_SENTINEL'})
    assert not reporter._activity


def test_independent_policy_accepts_only_provisioned_values(policy):
    digest = next(iter(policy.approved_digests))
    policy.authorize('b', 'security-run', digest, 'f' * 64)
    for peer, run, value, runtime in [('c', 'security-run', digest, 'f' * 64),
            ('b', 'observer-run', digest, 'f' * 64),
            ('b', 'security-run', '0' * 64, 'f' * 64),
            ('b', 'security-run', digest, 'e' * 64)]:
        with pytest.raises(PermissionError):
            policy.authorize(peer, run, value, runtime)


def test_pyc_header_is_checked_without_unmarshalling(tmp_path, policy):
    from protocol.artifacts import validate_artifact

    path = tmp_path / 'synthetic.pyc'
    path.write_bytes(importlib.util.MAGIC_NUMBER + b'\0' * 12 + b'not a code object')
    validate_artifact(path, 'python-pyc', policy.runtime)
    path.write_bytes(b'bad!' + b'\0' * 12)
    with pytest.raises(ValueError):
        validate_artifact(path, 'python-pyc', policy.runtime)


def test_client_transfers_without_execution_and_defers_ping(tmp_path, policy, monkeypatch):
    from dataclasses import replace
    from protocol.client import Client
    from protocol.messages import ArtifactAccept, ArtifactAck
    import protocol.client as module

    data = importlib.util.MAGIC_NUMBER + b'\0' * 12 + b'synthetic bytecode'
    path = tmp_path / 'fixture.pyc'
    path.write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    policy = replace(policy, approved_digests=frozenset({digest}))
    client = Client('127.0.0.1', 6001, 'a', trusted_context=policy)
    client._stream, client._peer_id = Mock(), 'b'
    monkeypatch.setattr(type(policy), 'authenticate', lambda *args: 'b')
    sent = []
    monkeypatch.setattr(module, 'write_message', lambda stream, message: sent.append(message))
    monkeypatch.setattr(module, 'read_message', lambda stream: (
        ArtifactAccept(sent[0].request_id, 'b') if len(sent) == 1
        else ArtifactAck(sent[0].request_id, 'b', digest)))
    ack = client.send_artifact(path, 'python-pyc')
    assert ack.digest == digest
    assert not any(type(message).__name__ == 'ExecuteRequest' for message in sent)
    count = len(sent)
    assert client.ping() is None
    assert len(sent) == count
    with pytest.raises(ValueError):
        client.send_infection()
    assert len(sent) == count


def test_control_character_output_fits_observer_frame():
    import json
    from protocol.observer_client import ObserverReporter

    reporter = ObserverReporter(SimpleNamespace(), ('127.0.0.1', 7000))
    reporter.activity({'event': 'completion', 'kind': 'artifact', 'status': 'success',
                       'stdout': '\0' * 8192, 'stderr': '\x01' * 8192})
    report = reporter._activity[0]
    assert len(json.dumps(report).encode()) < 64 * 1024
    assert report['data']['stdout_truncated'] and report['data']['stderr_truncated']


@pytest.mark.parametrize('field,value', [('payload', 'SENTINEL'), ('data', 'U0VOVElORUw='),
    ('path', '/private/file.pyc'), ('source_preview', 'legacy source'), ('error', '/private/file.pyc')])
def test_observer_rejects_transfer_fields_before_live_buffer_or_sqlite(tmp_path, field, value):
    from observer import ObserverService

    service = ObserverService(db_path=tmp_path / 'runs.sqlite', port=0, http_port=0)
    try:
        run = service.store.start({}, [('a', 'instance-a')])
        service._active_run = run
        with pytest.raises(ValueError):
            service._add_activity('a', 'instance-a', run,
                                  {'event': 'received', 'kind': 'artifact', field: value})
        assert not service.activity_after()['events']
        assert not service.store.events_page(run)['events']
    finally:
        service.close()


def test_old_source_and_new_artifact_saved_events_remain_readable(tmp_path):
    from observer import ObserverService

    service = ObserverService(db_path=tmp_path / 'runs.sqlite', port=0, http_port=0)
    try:
        run = service.store.start({}, [('a', 'instance-a')])
        service.store.record(run, 'activity', 'a', {'event': 'sent', 'source_preview': "print('old')"})
        service._active_run = run
        service._add_activity('a', 'instance-a', run, {'event': 'sent', 'kind': 'artifact',
                              'digest_prefix': 'a' * 12, 'artifact_kind': 'python-pyc'})
        events = service.store.events_page(run)['events']
        assert events[0]['data']['source_preview'] == "print('old')"
        assert events[1]['data']['digest_prefix'] == 'a' * 12
        assert len(service.store.timeline(run)['events']) == 2
        service.store.frame(run)
    finally:
        service.close()


@pytest.mark.parametrize('operation', ['send', 'execute'])
def test_missing_trusted_context_never_writes_to_peer(operation):
    from protocol.client import Client

    client = Client('127.0.0.1', 6001, 'a')
    client._stream, client._peer_id = Mock(), 'b'
    with pytest.raises(PermissionError):
        if operation == 'send':
            client.send_artifact('/missing/not-opened.pyc', 'python-pyc')
        else:
            client.execute_artifact('a' * 64)
    client._stream.write.assert_not_called()
    assert not hasattr(client, 'send_code')


@pytest.mark.parametrize('cert_id,claimed,expected', [('c', 'b', 'b'), ('b', 'b', 'c'), ('a', 'a', 'a')])
def test_certificate_identity_is_bound_to_claim_and_expected_peer(policy, cert_id, claimed, expected):
    sock = Mock(spec=ssl.SSLSocket)
    sock.getpeercert.return_value = {'subjectAltName': [('URI', 'urn:node:' + cert_id)]}
    with pytest.raises(PermissionError):
        policy.authenticate(sock, claimed, expected)


def test_plaintext_is_never_artifact_authentication(policy):
    with pytest.raises(PermissionError):
        policy.authenticate(SimpleNamespace(), 'b', 'b')


def test_client_staging_expiry_invalidates_connection(policy, monkeypatch):
    from protocol.client import Client
    import protocol.client as module

    client = Client('127.0.0.1', 6001, 'a', trusted_context=policy)
    stream = Mock()
    client._stream, client._peer_id = stream, 'b'
    client._staged = ('a' * 64, 1, {})
    monkeypatch.setattr(module.time, 'monotonic', lambda: 2)
    with pytest.raises(ConnectionError, match='expired'):
        client.ping()
    stream.close.assert_called_once()
    with pytest.raises(ConnectionError):
        client.execute_artifact('a' * 64)


def test_close_during_execution_authorization_cannot_use_stale_staging(policy, monkeypatch):
    import time
    from protocol.client import Client

    client = Client('127.0.0.1', 6001, 'a', trusted_context=policy)
    stream = Mock()
    client._stream, client._peer_id = stream, 'b'
    digest = next(iter(policy.approved_digests))
    client._staged = (digest, time.monotonic() + 30, {})
    monkeypatch.setattr(type(policy), 'authenticate', lambda *args: 'b')
    monkeypatch.setattr(type(policy), 'authorize', lambda *args: client.close())
    with pytest.raises(ConnectionError):
        client.execute_artifact(digest)
    stream.write.assert_not_called()


def test_pinned_interpreter_launch_uses_no_source_or_shell(tmp_path, policy, monkeypatch):
    from protocol import executor

    path = tmp_path / 'synthetic.pyc'
    path.write_bytes(importlib.util.MAGIC_NUMBER + b'\0' * 12 + b'synthetic')
    popen = Mock(side_effect=OSError('/private/sensitive/path'))
    monkeypatch.setattr(executor.subprocess, 'Popen', popen)
    result = executor.execute_artifact(path, 'python-pyc', policy.runtime)
    assert result.error == 'launch failed'
    assert popen.call_args.args == ([sys.executable, '-I', '-u', str(path)],)
    assert 'shell' not in popen.call_args.kwargs


def test_elf_target_and_loader_validation(tmp_path, policy):
    import struct
    from dataclasses import replace
    from protocol.artifacts import validate_artifact

    runtime = replace(policy.runtime, elf_loader=None)
    path = tmp_path / 'synthetic.elf'
    identification = b'\x7fELF' + bytes([2, 1, 1]) + b'\0' * 9
    header = struct.pack('<HHIQQQIHHHHHH', 2, 62, 1, 0x400000, 64, 0, 0, 64, 56, 1, 0, 0, 0)
    program = struct.pack('<IIQQQQQQ', 1, 5, 120, 0x400000, 0, 4, 4, 4096)
    path.write_bytes(identification + header + program + b'DATA')
    validate_artifact(path, 'linux-elf', runtime)
    with pytest.raises(ValueError):
        validate_artifact(path, 'linux-elf', replace(runtime, elf_loader='/wrong/loader'))
    with pytest.raises(ValueError):
        validate_artifact(path, 'linux-elf', replace(runtime, elf_machine=183))


@pytest.mark.parametrize('changes', [
    {'sequence': -1}, {'sequence': True}, {'data': '!!!'}, {'data': ''},
    {'data': 'YQ==\n'}, {'data': 'YQ==' * 20000},
])
def test_invalid_chunk_frames_are_rejected(changes):
    from dataclasses import replace
    from protocol.framing import ProtocolError, write_message
    from protocol.messages import ArtifactChunk

    chunk = replace(ArtifactChunk('transfer', 'a', 0, 'YQ=='), **changes)
    with pytest.raises(ProtocolError):
        write_message(io.BytesIO(), chunk)


def test_all_artifact_records_round_trip():
    from protocol.framing import read_message, write_message
    from protocol.messages import ArtifactOffer, ArtifactAccept, ArtifactChunk, ArtifactCommit, ArtifactAck, ExecuteRequest

    records = [ArtifactOffer('transfer', 'a', 'run', 'python-pyc', 1, 'a' * 64, 'f' * 64),
               ArtifactAccept('transfer', 'b'), ArtifactChunk('transfer', 'a', 0, 'YQ=='),
               ArtifactCommit('transfer', 'a'), ArtifactAck('transfer', 'b', 'a' * 64),
               ExecuteRequest('execute', 'a', 'a' * 64, 'run')]
    stream = io.BytesIO()
    for record in records:
        write_message(stream, record)
    stream.seek(0)
    assert [read_message(stream) for _ in records] == records


def test_old_source_request_is_not_a_v2_execution_request():
    from protocol.framing import ProtocolError, read_message
    with pytest.raises(ProtocolError):
        read_message(io.BytesIO(b'{"type":"execute_request","request_id":"r","node_id":"a","code_block":"pass"}\n'))


def test_file_close_failure_still_removes_staging_directory():
    """A failed buffered flush must not leave the private directory behind."""
    from protocol.artifacts import StagedArtifact
    from protocol.messages import ArtifactOffer

    stage = StagedArtifact(ArtifactOffer('r', 'a', 'run', 'python-pyc', 1, 'a' * 64, 'f' * 64))
    original = stage._file

    def close():
        original.close()
        raise OSError('simulated flush failure')

    stage._file = SimpleNamespace(close=close)
    try:
        with pytest.raises(OSError):
            stage.close()
        assert not stage.path.parent.exists()
    finally:
        stage._directory.cleanup()
