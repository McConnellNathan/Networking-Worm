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
    from protocol.executor import execute_code

    result = execute_code(source, timeout=2)

    assert result.status == status
    assert capfd.readouterr().out == output
    if status == "failure":
        assert result.error


def test_execution_happens_in_a_separate_process(capfd):
    """A different PID distinguishes a worker process from in-process execution."""
    from protocol.executor import execute_code

    result = execute_code("import os; print(os.getpid())", timeout=2)

    assert result.status == "success"
    assert int(capfd.readouterr().out.strip()) != os.getpid()


def test_timeout_stops_and_reaps_worker(monkeypatch):
    """Track real workers and verify termination plus collection of their exit status."""
    from protocol import executor

    processes = []
    popen = executor.subprocess.Popen

    def launch(*args, **kwargs):
        process = popen(*args, **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(executor.subprocess, "Popen", launch)
    try:
        result = executor.execute_code("import time; time.sleep(30)", timeout=0.2)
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


def test_client_handshake_and_repeated_requests_return_correlated_statuses(server, capfd):
    """A valid execution failure keeps the connection usable for subsequent work."""
    from protocol.client import Client

    client = Client(*server.address, node_id="a", timeout=3)
    try:
        assert client.connect().node_id == "b"
        first = client.send_code("print('remote hello')")
        second = client.send_code("raise ValueError('remote failure')")
        third = client.send_code("print('after failure')")
        assert (first.status, second.status, third.status) == ("success", "failure", "success")
        assert len({first.request_id, second.request_id, third.request_id}) == 3
        assert first.node_id == second.node_id == third.node_id == "b"
        assert second.error
        assert capfd.readouterr().out == "remote hello\nafter failure\n"
    finally:
        client.close()


@pytest.mark.parametrize("handshake", [None, "unknown", "a"])
def test_unregistered_or_mismatched_identity_cannot_execute(server, handshake, tmp_path):
    """Cover no handshake, an unknown ID, and a request that spoofs a registered ID.

    Rejection may close the connection or return failure. The source would create
    a temporary marker if executed, so rejection must leave that marker absent.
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
                    "r1", "impostor", f"open({str(marker)!r}, 'w').close()",
                ))
                stream.flush()
                response = read_message(stream)
            except (ProtocolError, ConnectionResetError, BrokenPipeError):
                response = None
            assert response is None or response.status == "failure"
    assert not marker.exists()
