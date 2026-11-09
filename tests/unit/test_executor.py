"""Launch failures are tested without actually executing submitted code."""

from unittest.mock import Mock

import pytest


@pytest.mark.parametrize("error", [OSError("cannot launch"), ValueError("embedded null byte")])
def test_launch_failure_returns_failure_status(monkeypatch, error):
    """OS and argument errors must become failure results before a worker starts."""
    from protocol import executor

    monkeypatch.setattr(executor.subprocess, "Popen", Mock(side_effect=error))
    result = executor._execute_argv(["/approved/runtime", "/private/artifact"], timeout=1)

    assert result.status == "failure"
    assert result.error


def test_output_thread_failure_releases_registered_worker(monkeypatch):
    """Failed capture setup must not leave a launched process without a timeout."""
    import io
    from protocol import executor

    process = Mock(stdout=io.BytesIO(), stderr=io.BytesIO())
    manager = Mock()
    manager.launch.return_value = process
    thread = Mock()
    thread.start.side_effect = RuntimeError('cannot start capture thread')
    monkeypatch.setattr(executor.threading, 'Thread', Mock(return_value=thread))
    result = executor._execute_argv(['/approved/artifact'], manager=manager)
    assert result.status == 'failure'
    manager.release.assert_called_once_with(process)
    assert process.stdout.closed and process.stderr.closed


def test_inherited_writer_cannot_block_output_cleanup(capsys):
    """A writer outside the managed group cannot hold the response indefinitely."""
    from concurrent.futures import ThreadPoolExecutor
    import os
    from protocol import executor

    read_fd, write_fd = os.pipe()
    stdout = os.fdopen(read_fd, 'rb')
    stderr_fd, stderr_writer = os.pipe()
    os.close(stderr_writer)
    process = Mock(stdout=stdout, stderr=os.fdopen(stderr_fd, 'rb'))
    process.wait.return_value = 0
    manager = Mock()
    manager.launch.return_value = process
    os.write(write_fd, b'visible output\n')
    with ThreadPoolExecutor(max_workers=1) as pool:
        work = pool.submit(executor._execute_argv, ['/mock/approved-artifact'], .1, manager=manager)
        try:
            result = work.result(timeout=2)
            assert result.status == 'success'
            assert result.stdout == 'visible output\n'
            assert result.stdout_truncated
            assert stdout.closed
            assert 'visible output' in capsys.readouterr().out
        finally:
            os.close(write_fd)
            work.result(timeout=2)


def test_output_capture_supports_high_numbered_descriptors(capsys):
    """Controllers with many open peer sockets still capture worker output."""
    import fcntl
    import os
    import resource
    from protocol import executor

    if resource.getrlimit(resource.RLIMIT_NOFILE)[0] <= 1024:
        pytest.skip('this descriptor limit cannot allocate a descriptor above FD_SETSIZE')
    read_fd, writer = os.pipe()
    try:
        high_fd = fcntl.fcntl(read_fd, fcntl.F_DUPFD_CLOEXEC, 1024)
    finally:
        os.close(read_fd)
    stderr_fd, stderr_writer = os.pipe()
    os.close(stderr_writer)
    os.write(writer, b'high descriptor output\n')
    os.close(writer)
    stdout, stderr = os.fdopen(high_fd, 'rb'), os.fdopen(stderr_fd, 'rb')
    process = Mock(stdout=stdout, stderr=stderr)
    process.wait.return_value = 0
    manager = Mock()
    manager.launch.return_value = process
    try:
        result = executor._execute_argv(['/mock/approved-artifact'], manager=manager)
        assert result.stdout == 'high descriptor output\n'
        assert 'high descriptor output' in capsys.readouterr().out
        assert stdout.closed and stderr.closed
    finally:
        stdout.close()
        stderr.close()
