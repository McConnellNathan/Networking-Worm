"""Receiver state-machine checks with synthetic bytes and fake transport/launch."""
import base64
from dataclasses import replace
import hashlib
import importlib.util
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from protocol.messages import (Hello, ArtifactOffer, ArtifactChunk, ArtifactCommit,
                               ArtifactAccept, ArtifactAck, ExecuteRequest)


@pytest.fixture
def receiver(monkeypatch):
    """Provide a deterministic clock and scripted frames without real TLS or sockets."""
    import ssl
    import sys
    import protocol.server as module
    from protocol.artifacts import TrustedRunContext, RuntimeSpec, PeerIdentity
    from protocol.executor import ExecutionResult

    data = importlib.util.MAGIC_NUMBER + b'\0' * 12 + b'SYNTHETIC_FILE_SENTINEL'
    digest = hashlib.sha256(data).hexdigest()
    tls_client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    tls_server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls_server.verify_mode = ssl.CERT_REQUIRED
    context = TrustedRunContext('security-run', 'b', (PeerIdentity('a', '127.0.0.1', 6000),),
        frozenset({digest}), RuntimeSpec('f' * 64, sys.executable, sys.version,
        importlib.util.MAGIC_NUMBER, 62, 2, 1, None), tls_client, tls_server)
    offer = ArtifactOffer('transfer', 'a', context.run_id, 'python-pyc', len(data), digest, 'f' * 64)
    clock = [0.0]
    monkeypatch.setattr(module.time, 'monotonic', lambda: clock[0])
    connection = Mock()
    monkeypatch.setattr(tls_server, 'wrap_socket', lambda *args, **kwargs: connection)
    monkeypatch.setattr(type(context), 'authenticate', lambda *args: 'a')
    launched_paths = []

    def execute(path, *args, **kwargs):
        assert path.exists()
        assert path.read_bytes() == data
        launched_paths.append(path)
        return ExecutionResult('success', stdout='ordinary worker output\n')

    launch = Mock(side_effect=execute)
    monkeypatch.setattr(module, 'execute_artifact', launch)
    stages = []
    owners = []
    real_staging = module.StagedArtifact

    def stage(record):
        instance = real_staging(record)
        stages.append(instance)
        return instance

    monkeypatch.setattr(module, 'StagedArtifact', stage)

    def run(frames, *, policy=context, delays=None):
        sent, activity = [], []
        stream = SimpleNamespace(deadline=0, sock=connection, close=Mock())
        stream.reset = lambda timeout: setattr(stream, 'deadline', clock[0] + timeout)
        records = iter([Hello('a'), *frames, None])

        def read(_):
            record = next(records)
            if delays and type(record) in delays:
                clock[0] += delays[type(record)]
            if clock[0] > stream.deadline:
                raise TimeoutError('scripted deadline exceeded')
            return record

        monkeypatch.setattr(module, 'DeadlineStream', lambda *args: stream)
        monkeypatch.setattr(module, 'read_message', read)
        monkeypatch.setattr(module, 'write_message', lambda stream, record:
                            sent.append((record, stream.deadline - clock[0])))
        server = module.Server('b', allowed_node_ids={'a'}, trusted_context=policy, on_activity=activity.append)
        owners.append((server, stream))
        server._handle(connection, ('127.0.0.1', 10000))
        assert all(not staged.path.exists() for staged in stages)
        return sent, activity

    return SimpleNamespace(run=run, offer=offer, context=context, data=data, digest=digest,
                           chunk=ArtifactChunk('transfer', 'a', 0, base64.b64encode(data).decode()),
                           commit=ArtifactCommit('transfer', 'a'), launch=launch,
                           paths=launched_paths, stages=stages, owners=owners, connection=connection)


def test_idle_time_does_not_consume_accepted_transfer_deadline(receiver):
    sent, _ = receiver.run([receiver.offer, receiver.chunk, receiver.commit],
                           delays={ArtifactOffer: 20, ArtifactChunk: 12})
    acceptance = next(remaining for record, remaining in sent if isinstance(record, ArtifactAccept))
    assert acceptance == 30
    assert any(isinstance(record, ArtifactAck) for record, _ in sent)
    receiver.launch.assert_not_called()


def test_transfer_then_explicit_single_use_execution(receiver):
    request = ExecuteRequest('execute', 'a', receiver.digest, 'security-run')
    sent, activity = receiver.run([receiver.offer, receiver.chunk, receiver.commit, request, request])
    assert any(isinstance(record, ArtifactAck) for record, _ in sent)
    receiver.launch.assert_called_once()
    assert not receiver.paths[0].exists()
    completion = next(event for event in activity if event.get('stage') == 'execution'
                      and event['event'] == 'completion')
    assert completion['stdout'] == 'ordinary worker output\n'


@pytest.mark.parametrize('fault', ['order', 'duplicate', 'missing', 'digest', 'size', 'identity', 'run', 'runtime', 'ping', 'expiry'])
def test_invalid_transfers_never_launch_and_always_cleanup(receiver, fault):
    from protocol.messages import PingRequest
    offer, chunk, commit = receiver.offer, receiver.chunk, receiver.commit
    frames = [offer, chunk, commit]
    delays = None
    if fault == 'order':
        frames[1] = replace(chunk, sequence=1)
    elif fault == 'duplicate':
        frames.insert(2, chunk)
    elif fault == 'missing':
        frames.pop(1)
    elif fault == 'digest':
        frames[1] = replace(chunk, data=base64.b64encode(b'x' * len(receiver.data)).decode())
    elif fault == 'size':
        frames[0] = replace(offer, size=offer.size - 1)
    elif fault == 'identity':
        frames[1] = replace(chunk, node_id='outsider')
    elif fault == 'run':
        frames[0] = replace(offer, run_id='observer-run')
    elif fault == 'runtime':
        frames[0] = replace(offer, runtime='e' * 64)
    elif fault == 'ping':
        frames.append(PingRequest('ping', 'a'))
    else:
        frames.append(ExecuteRequest('execute', 'a', receiver.digest, 'security-run'))
        delays = {ExecuteRequest: 31}
    receiver.run(frames, delays=delays)
    receiver.launch.assert_not_called()


def test_chunks_do_not_extend_absolute_deadline(receiver):
    sent, _ = receiver.run([receiver.offer, receiver.chunk, receiver.commit],
                           delays={ArtifactChunk: 20, ArtifactCommit: 11})
    assert not any(isinstance(record, ArtifactAck) for record, _ in sent)
    receiver.launch.assert_not_called()


def test_rejected_offer_reports_sanitized_verification_failure(receiver):
    offer = replace(receiver.offer, digest='0' * 64)
    _, activity = receiver.run([offer])
    assert any(event.get('stage') == 'verification' and event.get('status') == 'failure'
               for event in activity)
    assert not receiver.stages
    receiver.launch.assert_not_called()


def test_cleanup_io_failure_still_releases_transport_and_capacity(receiver, monkeypatch):
    """Disk cleanup failure must not bypass the remaining connection finalizers."""
    from protocol.artifacts import StagedArtifact
    original = StagedArtifact.close

    def failing_close(stage):
        original(stage)
        raise OSError('simulated cleanup failure')

    monkeypatch.setattr(StagedArtifact, 'close', failing_close)
    receiver.run([receiver.offer, receiver.chunk])
    server, stream = receiver.owners[-1]
    stream.close.assert_called_once()
    assert receiver.connection not in server._connections
    assert not server._handlers
