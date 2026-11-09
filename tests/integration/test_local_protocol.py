"""Opt-in checks with real loopback sockets and benign Python subprocesses.

Run with ``python -m pytest tests/integration --run-local-integration``. The timeout
cleanup assertion uses POSIX child-process APIs, matching the Fedora/Linux target.
These tests validate local behavior, not experiment isolation.
"""

import os
import socket

import pytest


pytestmark = pytest.mark.local_integration


@pytest.mark.parametrize(("source", "status", "output"), [
    ("print('Hello, world!')", "success", "Hello, world!\n"),
    ("a, b = 0, 1\nfor _ in range(10):\n    a, b = b, a + b\nprint(a)", "success", "55\n"),
    ("print(sum(range(1, 11)))", "success", "55\n"),
    ("raise RuntimeError('example failure')", "failure", ""),
])
def test_literal_source_execution_reports_status_and_prints_stdout(source, status, output, capfd):
    """Capture inherited child stdout with file descriptors, not Python-only capture."""
    from conftest import run_local_worker

    result = run_local_worker(source, timeout=2)

    assert result.status == status
    assert capfd.readouterr().out == output
    if status == "failure":
        assert result.error


def test_execution_happens_in_a_separate_process(capfd):
    """A different PID distinguishes a worker process from in-process execution."""
    from conftest import run_local_worker

    result = run_local_worker("import os; print(os.getpid())", timeout=2)

    assert result.status == "success"
    assert int(capfd.readouterr().out.strip()) != os.getpid()


def test_timeout_stops_and_reaps_worker(monkeypatch):
    """Track real workers and verify termination plus collection of their exit status."""
    from protocol import executor
    from conftest import run_local_worker

    processes = []
    popen = executor.subprocess.Popen

    def launch(*args, **kwargs):
        process = popen(*args, **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(executor.subprocess, "Popen", launch)
    try:
        result = run_local_worker("import time; time.sleep(30)", timeout=0.2)
        assert result.status == "failure"
        assert "timeout" in result.error.lower() or "timed out" in result.error.lower()
        assert processes
        for process in processes:
            assert process.returncode is not None
            with pytest.raises(ChildProcessError):
                os.waitpid(process.pid, os.WNOHANG)
    finally:
        # Also clean up if the implementation fails an assertion and leaves a worker.
        for process in processes:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=3)


@pytest.fixture
def server():
    """Start an allowlisted listener on an OS-assigned port and close it after use."""
    from protocol.server import Server

    instance = Server(node_id="b", host="127.0.0.1", port=0, allowed_node_ids={"a"})
    try:
        instance.start()
        yield instance
    finally:
        instance.close()


def test_client_handshake_and_repeated_requests_return_correlated_statuses(artifact_pair, capfd):
    """A valid execution failure permits reuse, with a fresh transfer each time."""
    from conftest import run_local_worker
    pair = artifact_pair
    sources = iter(["print('remote hello')", "raise ValueError('remote failure')", "print('after failure')"])
    # Only test-owned commands execute. Received synthetic bytes never execute.
    pair.launch.side_effect = lambda path, kind, runtime, **options: run_local_worker(next(sources), **options)
    client = pair.connect()
    responses = []
    for _ in range(3):
        ack = client.send_artifact(pair.path, 'python-pyc')
        responses.append(client.execute_artifact(ack.digest))
    assert [r.status for r in responses] == ['success', 'failure', 'success']
    assert len({r.request_id for r in responses}) == 3
    assert all(r.node_id == 'b' for r in responses)
    assert responses[1].error
    assert capfd.readouterr().out == 'remote hello\nafter failure\n'


@pytest.mark.parametrize("handshake", [None, "unknown", "a"])
def test_unregistered_or_mismatched_identity_cannot_execute(server, handshake, tmp_path):
    """Cover no handshake, an unknown ID, and a request that spoofs a registered ID.

    Rejection may close the connection or return failure. No staged artifact exists; rejection must not create any worker marker.
    """
    from protocol.framing import ProtocolError, read_message, write_message
    from protocol.messages import Hello, ExecuteRequest

    marker = tmp_path / "must-not-exist"
    with socket.create_connection(server.address, timeout=3) as sock:
        with sock.makefile("rwb") as stream:
            if handshake is not None:
                write_message(stream, Hello(handshake))
                stream.flush()
                if handshake == "a":
                    assert read_message(stream).node_id == "b"
            try:
                write_message(stream, ExecuteRequest(
                    "r1", "impostor", "a" * 64, "test-security-run",
                ))
                stream.flush()
                response = read_message(stream)
            except (ProtocolError, ConnectionResetError, BrokenPipeError):
                response = None
            assert response is None or response.status == "failure"
    assert not marker.exists()
