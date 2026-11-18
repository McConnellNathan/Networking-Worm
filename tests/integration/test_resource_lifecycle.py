"""Benign local acceptance checks for workers, concurrency and shutdown."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import signal
import socket
from threading import Event
import time

import pytest

pytestmark = pytest.mark.local_integration


def _running(pid):
    try:
        # A killed orphan may await the container init's reaper; it cannot run.
        state = Path(f'/proc/{pid}/stat').read_text().split(') ', 1)[1].split()[0]
        return state not in ('Z', 'X')
    except FileNotFoundError:
        return False


def test_descendant_is_killed_even_after_direct_child_exits(tmp_path):
    from conftest import run_local_worker
    pidfile = tmp_path / 'descendant'
    child = (
        'import os, signal, time\n'
        'signal.signal(signal.SIGTERM, signal.SIG_IGN)\n'
        f'open({str(pidfile)!r}, "w").write(str(os.getpid()))\n'
        'time.sleep(30)'
    )
    source = (
        'import subprocess, sys, time\nfrom pathlib import Path\n'
        f'subprocess.Popen([sys.executable, "-c", {child!r}])\n'
        'deadline = time.monotonic() + 2\n'
        f'while not Path({str(pidfile)!r}).exists():\n'
        '    assert time.monotonic() < deadline\n    time.sleep(0.01)\n'
    )
    pid = None
    try:
        assert run_local_worker(source, timeout=3).status == 'success'
        pid = int(pidfile.read_text())
        deadline = time.monotonic() + 2
        while _running(pid) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert not _running(pid), 'descendant survived process-group cleanup'
    finally:
        if pid is not None and _running(pid):
            os.kill(pid, signal.SIGKILL)


def test_shutdown_racing_with_launch_cannot_miss_worker(monkeypatch):
    from protocol import executor
    from conftest import run_local_worker
    entered, release, closing = Event(), Event(), Event()
    processes = []
    real_popen = executor.subprocess.Popen

    def launch(*args, **kwargs):
        process = real_popen(*args, **kwargs)
        processes.append(process)
        entered.set()
        assert release.wait(3)
        return process

    monkeypatch.setattr(executor.subprocess, 'Popen', launch)
    manager = executor.ExecutionManager()

    def close():
        closing.set()
        manager.close()

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            work = pool.submit(run_local_worker, 'import time; time.sleep(30)', 4, manager=manager)
            assert entered.wait(2)
            shutdown = pool.submit(close)
            assert closing.wait(2)
            release.set()
            shutdown.result(timeout=3)
            assert work.result(timeout=3).status == 'failure'
        assert processes and all(p.poll() is not None for p in processes)
        assert run_local_worker('pass', manager=manager).status == 'failure'
        assert len(processes) == 1
    finally:
        release.set()
        for process in processes:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=3)


def test_separate_connections_execute_concurrently(tmp_path, artifact_pair):
    """Two authenticated handlers can run test-owned workers concurrently."""
    from queue import Queue
    from conftest import run_local_worker
    pair = artifact_pair
    clients = [pair.connect(name) for name in ('a', 'c')]
    sources = Queue()
    for own, other in [('a', 'c'), ('c', 'a')]:
        sources.put(
            'from pathlib import Path\nimport time\n'
            f'Path({str(tmp_path / own)!r}).touch()\n'
            f'while not Path({str(tmp_path / other)!r}).exists():\n    time.sleep(0.01)\n'
        )
    pair.launch.side_effect = lambda path, kind, runtime, **options: run_local_worker(sources.get_nowait(), **options)
    for client in clients:
        client.send_artifact(pair.path, 'python-pyc')
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda client: client.execute_artifact(pair.digest), clients))
    assert [result.status for result in results] == ['success', 'success']


def test_server_shutdown_stops_active_worker_and_releases_port(tmp_path, artifact_pair):
    from conftest import run_local_worker
    pair = artifact_pair
    server = pair.server
    marker = tmp_path / 'pid'
    source = f'import os,time; open({str(marker)!r}, "w").write(str(os.getpid())); time.sleep(30)'
    pair.launch.side_effect = lambda path, kind, runtime, **options: run_local_worker(source, **options)
    client = pair.connect()
    client.send_artifact(pair.path, 'python-pyc')
    address = server.address
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.execute_artifact, pair.digest)
        deadline = time.monotonic() + 2
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert marker.exists()
        started = time.monotonic()
        server.close()
        assert time.monotonic() - started < 4
        with pytest.raises((OSError, ValueError)):
            pending.result(timeout=2)
    assert not _running(int(marker.read_text()))
    with socket.socket() as replacement:
        replacement.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        replacement.bind(address)
    server.close()


def test_default_execution_timeout_delivers_failure_before_client_deadline(artifact_pair):
    from conftest import run_local_worker
    pair = artifact_pair
    sources = iter(['import time; time.sleep(30)', 'pass'])
    pair.launch.side_effect = lambda path, kind, runtime, **options: run_local_worker(next(sources), **options)
    client = pair.connect()
    client.send_artifact(pair.path, 'python-pyc')
    result = client.execute_artifact(pair.digest)
    assert result.status == 'failure'
    assert 'timed out' in result.error
    client.send_artifact(pair.path, 'python-pyc')
    assert client.execute_artifact(pair.digest).status == 'success'


def test_empty_admission_list_denies_registration():
    from protocol.client import Client
    from protocol.server import Server
    server = Server('b', port=0)
    client = None
    try:
        server.start()
        client = Client(*server.address, node_id='a', timeout=1)
        with pytest.raises((OSError, ValueError)):
            client.connect()
    finally:
        if client is not None:
            client.close()
        server.close()


def test_handshake_deadline_releases_capacity_even_for_dribbling_input():
    from protocol.client import Client
    from protocol.server import Server
    server = Server('b', port=0, allowed_node_ids={'a'}, max_clients=1, handshake_timeout=0.15)
    client = None
    try:
        server.start()
        with socket.create_connection(server.address, timeout=1) as pending:
            # Regular input must not reset the absolute handshake deadline.
            deadline = time.monotonic() + 0.4
            while time.monotonic() < deadline:
                try:
                    pending.sendall(b' ')
                except (BrokenPipeError, ConnectionResetError):
                    break
                time.sleep(0.03)
            try:
                assert pending.recv(1) == b''
            except ConnectionResetError:
                pass
        client = Client(*server.address, node_id='a', timeout=1)
        assert client.connect().node_id == 'b'
    finally:
        if client is not None:
            client.close()
        server.close()
