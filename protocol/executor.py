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

    def launch(self, source):
        with self._lock:
            if self._closed:
                raise OSError('executor is closed')
            process = subprocess.Popen(
                [sys.executable, '-I', '-u', '-c', source],
                stdin=subprocess.DEVNULL, start_new_session=True,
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


def execute_code(source, timeout=5, *, manager=None, cleanup_timeout=2):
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
        process = owner.launch(source)
    except (OSError, ValueError) as error:
        return ExecutionResult('failure', str(error)[:MAX_ERROR_CHARS] or 'launch failed')
    try:
        try:
            code = process.wait(timeout=timeout)
            result = ExecutionResult('success') if code == 0 else ExecutionResult('failure', f'exit status {code}')
        except subprocess.TimeoutExpired:
            result = ExecutionResult('failure', 'execution timed out')
    finally:
        owner.release(process)
    return result
