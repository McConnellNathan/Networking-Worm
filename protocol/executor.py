"""Fresh interpreters with bounded POSIX process-group cleanup, not a sandbox."""
from dataclasses import dataclass
import math
import os
import signal
import subprocess
import sys
import threading
import time

from .framing import MAX_ERROR_CHARS


@dataclass(frozen=True)
class ExecutionResult:
    """Execution outcome; stdout and stderr remain on the server."""
    status: str
    error: str | None = None
    stdout: str | None = None
    stderr: str | None = None
    stdout_truncated: bool = False
    stderr_truncated: bool = False


def positive_timeout(value):
    """Validate finite, positive deadlines before acquiring resources."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ValueError('timeout must be finite and positive')
    return value


def _signal_group(process, signum):
    try:
        os.killpg(process.pid, signum)
    except ProcessLookupError:
        pass


def _cleanup(process, timeout):
    deadline = time.monotonic() + timeout
    _signal_group(process, signal.SIGTERM)
    try:
        process.wait(timeout=timeout / 2)
    except subprocess.TimeoutExpired:
        pass
    finally:
        # Also remove descendants when the direct child already exited.
        _signal_group(process, signal.SIGKILL)
    process.wait(timeout=max(0.001, deadline - time.monotonic()))


class ExecutionManager:
    """Register launches atomically with shutdown so no worker is missed."""

    def __init__(self, cleanup_timeout=2):
        self.cleanup_timeout = positive_timeout(cleanup_timeout)
        self._lock = threading.Lock()
        self._processes = set()
        self._closed = False

    def launch(self, source, *, capture=False):
        with self._lock:
            if self._closed:
                raise OSError('executor is closed')
            process = subprocess.Popen(
                [sys.executable, '-I', '-u', '-c', source],
                stdin=subprocess.DEVNULL, start_new_session=True,
                stdout=subprocess.PIPE if capture else None,
                stderr=subprocess.PIPE if capture else None,
            )
            self._processes.add(process)
            return process

    def release(self, process):
        try:
            _cleanup(process, self.cleanup_timeout)
        finally:
            with self._lock:
                self._processes.discard(process)

    def close(self):
        """Stop all registered groups within one shared cleanup deadline."""
        with self._lock:
            self._closed = True
            processes = tuple(self._processes)
        deadline = time.monotonic() + self.cleanup_timeout
        for process in processes:
            _signal_group(process, signal.SIGTERM)
        for process in processes:
            try:
                process.wait(timeout=max(0, (deadline - time.monotonic()) / 2))
            except subprocess.TimeoutExpired:
                pass
        for process in processes:
            _signal_group(process, signal.SIGKILL)
        for process in processes:
            process.wait(timeout=max(0.001, deadline - time.monotonic()))


def execute_code(source, timeout=5, *, manager=None, cleanup_timeout=2, on_slow=None, capture=True):
    """Run literal source with inherited output and no stdin; return bounded errors.

    Code runs with this user's permissions. Isolation flags and process groups
    do not prevent deliberately escaping code from accessing host resources.
    """
    positive_timeout(timeout)
    positive_timeout(cleanup_timeout)
    if not isinstance(source, str):
        raise ValueError('source must be a string')
    owner = manager if manager is not None else ExecutionManager(cleanup_timeout)
    try:
        process = owner.launch(source, capture=capture)
    except (OSError, ValueError) as error:
        return ExecutionResult('failure', str(error)[:MAX_ERROR_CHARS] or 'launch failed')
    output = {}
    threads = []
    if capture:
        def drain(name, pipe, terminal):
            retained = bytearray()
            truncated = False
            try:
                while True:
                    chunk = pipe.read(4096)
                    if not chunk:
                        break
                    try:
                        terminal.buffer.write(chunk)
                        terminal.flush()
                    except (OSError, AttributeError):
                        terminal.write(chunk.decode('utf-8', 'replace'))
                        terminal.flush()
                    remaining = 8192 - len(retained)
                    retained.extend(chunk[:remaining])
                    truncated |= len(chunk) > remaining
            finally:
                output[name] = (retained.decode('utf-8', 'replace') or None, truncated)
                pipe.close()
        for name, pipe, terminal in (('stdout', process.stdout, sys.stdout),
                                     ('stderr', process.stderr, sys.stderr)):
            thread = threading.Thread(target=drain, args=(name, pipe, terminal), daemon=True)
            threads.append(thread)
            thread.start()
    try:
        try:
            deadline = time.monotonic() + timeout
            next_slow = time.monotonic() + 1
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(process.args, timeout)
                try:
                    code = process.wait(timeout=min(remaining, max(0.001, next_slow - time.monotonic())))
                    break
                except subprocess.TimeoutExpired:
                    if time.monotonic() >= next_slow:
                        if on_slow is not None:
                            on_slow(time.monotonic() - (deadline - timeout))
                        next_slow += 1
            result = ExecutionResult('success') if code == 0 else ExecutionResult('failure', f'exit status {code}')
        except subprocess.TimeoutExpired:
            result = ExecutionResult('failure', 'execution timed out')
    finally:
        owner.release(process)
        for thread in threads:
            thread.join(timeout=1)
    if capture:
        stdout, stdout_truncated = output.get('stdout', (None, False))
        stderr, stderr_truncated = output.get('stderr', (None, False))
        return ExecutionResult(result.status, result.error, stdout, stderr, stdout_truncated, stderr_truncated)
    return result
