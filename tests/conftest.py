"""Shared pytest hooks for the protocol suite.

Unit tests run by default. Tests marked ``local_integration`` are still collected,
but skipped unless ``--run-local-integration`` is supplied. This prevents a normal
test run from opening listeners or launching test workers.
"""

import pytest
from pathlib import Path
import sys


def run_local_worker(source, *args, **kwargs):
    """Exercise launch machinery with benign test-owned source, never peer data."""
    from protocol.executor import _execute_argv
    return _execute_argv([sys.executable, '-I', '-u', '-c', source], *args, **kwargs)


@pytest.fixture
def tls_policy():
    """Build test-only controller doubles using public, disposable test credentials."""
    import importlib.util
    import ssl
    from protocol.artifacts import TrustedRunContext, RuntimeSpec, PeerIdentity

    root = Path(__file__).parent / 'fixtures' / 'tls'

    def build(node_id, peers, digests):
        client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server.verify_mode = ssl.CERT_REQUIRED
        for context in (client, server):
            context.load_verify_locations(root / 'ca.pem')
            context.load_cert_chain(root / f'{node_id}.pem', root / f'{node_id}-key.pem')
        return TrustedRunContext('test-security-run', node_id,
            tuple(PeerIdentity(name, *address) for name, address in peers), frozenset(digests),
            RuntimeSpec('f' * 64, sys.executable, sys.version, importlib.util.MAGIC_NUMBER,
                        62, 2, 1, None), client, server)
    return build


@pytest.fixture
def artifact_pair(tmp_path, monkeypatch, tls_policy):
    """Use real loopback mTLS, synthetic non-code bytes, and mocked artifact launch."""
    import hashlib
    import importlib.util
    from types import SimpleNamespace
    from unittest.mock import Mock
    from protocol.client import Client
    from protocol.executor import ExecutionResult
    from protocol.server import Server

    data = importlib.util.MAGIC_NUMBER + b'\0' * 12 + b'SYNTHETIC_NOT_EXECUTABLE'
    path = tmp_path / 'synthetic.pyc'
    path.write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    server = Server('b', port=0, allowed_node_ids={'a', 'c'},
                    trusted_context=tls_policy('b', [('a', ('127.0.0.1', 6000)),
                                                   ('c', ('127.0.0.1', 6002))], {digest}))
    launch = Mock(return_value=ExecutionResult('success'))
    monkeypatch.setattr('protocol.server.execute_artifact', launch)
    clients = []
    try:
        server.start()
        def connect(node_id='a'):
            client = Client(*server.address, node_id=node_id,
                            trusted_context=tls_policy(node_id, [('b', server.address)], {digest}))
            clients.append(client)
            client.connect()
            return client
        yield SimpleNamespace(server=server, connect=connect, path=path, digest=digest,
                              data=data, launch=launch)
    finally:
        for client in clients:
            client.close()
        server.close()


def pytest_addoption(parser):
    """Register the command-line switch used to enable local integration tests."""
    parser.addoption(
        "--run-local-integration", action="store_true", default=False,
        help="Run local socket/subprocess tests; no VMs or containers are started.",
    )


def pytest_collection_modifyitems(config, items):
    """Apply the opt-in gate after collection, before any fixtures are created."""
    if config.getoption("--run-local-integration"):
        return
    skip = pytest.mark.skip(reason="requires --run-local-integration")
    for item in items:
        if "local_integration" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(autouse=True)
def _reset_address_allowlist():
    """The topology allowlist is process-wide; never let one test widen another."""
    from protocol import validation
    saved = set(validation._allowed)
    yield
    validation._allowed.clear()
    validation._allowed.update(saved)


@pytest.fixture(autouse=True)
def _restore_supermin_env(monkeypatch):
    """Entry points export SUPERMIN_* via preflight.apply_guestfs_env(); keep it per test."""
    import os
    for name in ("SUPERMIN_KERNEL", "SUPERMIN_MODULES"):
        if name in os.environ:
            monkeypatch.setenv(name, os.environ[name])
        else:
            monkeypatch.delenv(name, raising=False)
