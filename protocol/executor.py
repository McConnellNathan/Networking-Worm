"""Approved command vectors with bounded POSIX process-group cleanup, not a sandbox."""

import math
import os
import selectors
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass


@dataclass(frozen=True)
class ExecutionResult:
    """Outcome and bounded activity output; peer responses carry status only."""

    status: str
    error: str | None = None
    stdout: str | None = None
    stderr: str | None = None
    stdout_truncated: bool = False
    stderr_truncated: bool = False


def positive_timeout(value):
    """Validate finite, positive deadlines before acquiring resources."""
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError("timeout must be finite and positive")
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

    def launch(self, argv, *, capture=False):
        """Launch an argument vector atomically with shutdown; never invoke a shell."""
        with self._lock:
            if self._closed:
                raise OSError("executor is closed")
            process = subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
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


def _drain_output(name, pipe, terminal, output, stopped):
    """Drain a reader-owned pipe, stopping even if an inherited writer survives.

    Nonblocking descriptor reads avoid BufferedReader's blocking read lock. Only
    this thread closes the pipe. After managed-process cleanup, drain available
    bytes for at most 200 ms and mark incomplete output as truncated.
    """
    retained = bytearray()
    truncated = False
    finish_by = None
    try:
        descriptor = pipe.fileno()
        os.set_blocking(descriptor, False)
        with selectors.DefaultSelector() as poller:
            poller.register(descriptor, selectors.EVENT_READ)
            while True:
                if stopped.is_set():
                    if finish_by is None:
                        finish_by = time.monotonic() + 0.2
                    if time.monotonic() >= finish_by:
                        truncated = True
                        break
                ready = poller.select(timeout=0.05)
                if not ready:
                    if stopped.is_set():
                        truncated = True
                        break
                    continue
                try:
                    chunk = os.read(descriptor, 4096)
                except BlockingIOError:
                    continue
                if not chunk:
                    break
                remaining = 8192 - len(retained)
                retained.extend(chunk[:remaining])
                truncated |= len(chunk) > remaining
                try:
                    terminal.buffer.write(chunk)
                    terminal.flush()
                except (OSError, AttributeError, ValueError):
                    try:
                        terminal.write(chunk.decode("utf-8", "replace"))
                        terminal.flush()
                    except (OSError, ValueError):
                        pass  # A closed terminal must not stop pipe capture.
    except OSError:
        truncated = True
    finally:
        output[name] = (retained.decode("utf-8", "replace") or None, truncated)
        pipe.close()


def _execute_argv(
    argv, timeout=5, *, manager=None, cleanup_timeout=2, on_slow=None, capture=True
):
    """Run an already validated command with bounded capture and group cleanup.

    Internal launch machinery is not a sandbox or an authorization boundary.
    The peer server must authorize and reverify an artifact before reaching it.
    """
    positive_timeout(timeout)
    positive_timeout(cleanup_timeout)
    if (
        not isinstance(argv, (tuple, list))
        or not argv
        or any(not isinstance(arg, str) for arg in argv)
    ):
        raise ValueError("argv must be a nonempty sequence of strings")
    owner = manager if manager is not None else ExecutionManager(cleanup_timeout)
    try:
        process = owner.launch(argv, capture=capture)
    except (OSError, ValueError):
        # OS errors often contain private artifact paths; never forward their text.
        return ExecutionResult("failure", "launch failed")
    output = {}
    threads = []
    reader_pipes = set()
    stopped = threading.Event()
    try:
        if capture:
            for name, pipe, terminal in (
                ("stdout", process.stdout, sys.stdout),
                ("stderr", process.stderr, sys.stderr),
            ):
                thread = threading.Thread(
                    target=_drain_output,
                    args=(name, pipe, terminal, output, stopped),
                    daemon=True,
                )
                thread.start()
                threads.append(thread)
                reader_pipes.add(pipe)
        try:
            deadline = time.monotonic() + timeout
            next_slow = time.monotonic() + 1
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(process.args, timeout)
                try:
                    code = process.wait(
                        timeout=min(remaining, max(0.001, next_slow - time.monotonic()))
                    )
                    break
                except subprocess.TimeoutExpired:
                    if time.monotonic() >= next_slow:
                        if on_slow is not None:
                            on_slow(time.monotonic() - (deadline - timeout))
                        next_slow += 1
            result = (
                ExecutionResult("success")
                if code == 0
                else ExecutionResult("failure", f"exit status {code}")
            )
        except subprocess.TimeoutExpired:
            result = ExecutionResult("failure", "execution timed out")
    except RuntimeError:
        result = ExecutionResult("failure", "launch failed")
    finally:
        try:
            owner.release(process)
        finally:
            stopped.set()
            deadline = time.monotonic() + 1
            for thread in threads:
                thread.join(timeout=max(0, deadline - time.monotonic()))
            if capture:
                # A started reader owns its pipe, including closure. Closing its
                # buffered stream here could wait indefinitely for a read lock.
                for pipe in (process.stdout, process.stderr):
                    if pipe is not None and pipe not in reader_pipes:
                        pipe.close()
    if capture:
        stdout, stdout_truncated = output.get("stdout", (None, True))
        stderr, stderr_truncated = output.get("stderr", (None, True))
        return ExecutionResult(
            result.status,
            result.error,
            stdout,
            stderr,
            stdout_truncated,
            stderr_truncated,
        )
    return result


def execute_artifact(path, kind, runtime, **options):
    """Run a previously authorized artifact using the pinned runtime without a shell.

    The caller owns the private file lifetime and must check trusted run policy.
    This final format check never unmarshals Python bytecode in the node process.
    """
    from .artifacts import validate_artifact

    try:
        validate_artifact(path, kind, runtime)
        if kind == "python-pyc":
            argv = [runtime.python_executable, "-I", "-u", str(path)]
        else:
            os.chmod(path, 0o700)
            argv = [str(path)]
    except (OSError, ValueError):
        return ExecutionResult("failure", "launch failed")
    return _execute_argv(argv, **options)
