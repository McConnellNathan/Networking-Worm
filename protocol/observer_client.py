"""Best-effort, bidirectional observer reporting on one connection."""

import json
import logging
import socket
import threading
import time
import uuid
from collections import deque

from .activity import observer_metadata
from .validation import endpoint

logger = logging.getLogger(__name__)
MAX_COMMAND_BYTES = 64 * 1024


class ObserverReporter:
    """Report snapshots and acknowledge experiment controls without forwarding code."""

    def __init__(self, node, address, *, heartbeat_interval=2, retry_delay=0.2):
        self.node = node
        self.address = endpoint(*address)
        if heartbeat_interval <= 0 or retry_delay <= 0:
            raise ValueError("observer timing must be positive")
        self.heartbeat_interval = heartbeat_interval
        self.retry_delay = retry_delay
        self.instance_id = uuid.uuid4().hex
        self._changed = threading.Event()
        self._stop = threading.Event()
        self._socket = None
        self._lock = threading.Lock()
        self._thread = None
        self.run_id = None
        self._activity = deque(maxlen=1000)
        self._activity_lost = {}
        self._activity_lock = threading.Lock()
        # Infection handshake: each state snapshot carries a sequence number,
        # and the observer acknowledges it once saved.
        self._seq = 0
        self._unacked = {}
        self._infection_recorded = threading.Event()

    def activity(self, event):
        """Queue a bounded event without slowing peer traffic when the observer is down."""
        event = observer_metadata(event)
        with self._activity_lock:
            if len(self._activity) == self._activity.maxlen:
                dropped = self._activity.popleft()
                run_id = dropped["run_id"]
                self._activity_lost[run_id] = self._activity_lost.get(run_id, 0) + 1
            self._activity.append(
                {
                    "type": "activity",
                    "instance_id": self.instance_id,
                    "run_id": self.run_id,
                    "data": event,
                }
            )
        self._changed.set()

    def _flush_activity(self, sock):
        """Send a small batch so control commands and heartbeats remain responsive."""
        for _ in range(4):
            with self._activity_lock:
                run_id, lost = next(iter(self._activity_lost.items()), (None, 0))
                entry = (
                    self._activity.popleft() if not lost and self._activity else None
                )
            if lost:
                self._send(
                    sock,
                    {
                        "type": "activity",
                        "instance_id": self.instance_id,
                        "run_id": run_id,
                        "data": {"event": "lost", "count": lost},
                    },
                )
                with self._activity_lock:
                    remaining = self._activity_lost[run_id] - lost
                    if remaining:
                        self._activity_lost[run_id] = remaining
                    else:
                        del self._activity_lost[run_id]
                continue
            if entry is None:
                return
            try:
                self._send(sock, entry)
            except OSError:
                with self._activity_lock:
                    if len(self._activity) == self._activity.maxlen:
                        dropped = self._activity.pop()
                        dropped_run = dropped["run_id"]
                        self._activity_lost[dropped_run] = (
                            self._activity_lost.get(dropped_run, 0) + 1
                        )
                    self._activity.appendleft(entry)
                raise

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()

    def changed(self):
        self._changed.set()

    def _snapshot(self, kind):
        self._seq += 1
        health = self.node.health
        self._unacked[self._seq] = health
        snapshot = {
            "type": kind,
            "node_id": self.node.node_id,
            "instance_id": self.instance_id,
            "health": health,
            "peers": self.node.connected_peer_ids(),
            "seq": self._seq,
        }
        infected_by = getattr(self.node, "infected_by", None)
        if health == "infected" and infected_by is not None:
            snapshot["infected_by"] = infected_by
        return snapshot

    def _state_acknowledged(self, seq):
        if type(seq) is not int or seq < 0:
            raise ValueError("invalid state acknowledgement")
        for number in [n for n in self._unacked if n <= seq]:
            if self._unacked.pop(number) == "infected":
                self._infection_recorded.set()

    def wait_infection_recorded(self, poll=0.1):
        """Block until the observer has saved this node's infected state.

        Returns False instead if the node stops or the reporter closes first:
        an infection the observer never recorded must not spread.
        """
        while not self._infection_recorded.wait(poll):
            if self._stop.is_set() or self.node.stop_requested.is_set():
                return False
        return True

    @staticmethod
    def _send(sock, value):
        sock.sendall((json.dumps(value, separators=(",", ":")) + "\n").encode("utf-8"))

    def _handle_command(self, sock, command):
        if isinstance(command, dict) and command.get("type") == "state_ack":
            self._state_acknowledged(command.get("seq"))
            return False
        if (
            not isinstance(command, dict)
            or not isinstance(command.get("run_id"), str)
            or not command["run_id"]
        ):
            raise ValueError("invalid observer command")
        kind, run_id = command.get("type"), command["run_id"]
        if kind == "start_run":
            accepted = self.run_id is None or self.run_id == run_id
            if accepted:
                self.run_id = run_id
            self._send(
                sock, {"type": "start_ack", "run_id": run_id, "accepted": accepted}
            )
        elif kind == "run_active":
            # The observer has recorded the run; events from now on are saved.
            if self.run_id == run_id:
                self.node.on_run_started()
        elif kind == "terminate":
            self._send(sock, {"type": "terminate_ack", "run_id": run_id})
            if self.run_id is None or self.run_id == run_id:
                self.node.request_stop()
                return True
        elif kind == "shutdown":
            self._send(sock, {"type": "shutdown_ack", "run_id": run_id})
            self.node.request_stop()
            return True
        else:
            raise ValueError("unknown observer command")
        return False

    def _run(self):
        delay = self.retry_delay
        while not self._stop.is_set() and not self.node.stop_requested.is_set():
            current = None
            try:
                current = socket.create_connection(self.address, timeout=1)
                current.settimeout(0.2)
                with self._lock:
                    self._socket = current
                # A snapshot sent on an earlier connection may never be acked.
                self._unacked.clear()
                self._changed.clear()
                self._send(current, self._snapshot("register"))
                delay = self.retry_delay
                buffer = bytearray()
                next_heartbeat = time.monotonic() + self.heartbeat_interval
                while not self._stop.is_set() and not self.node.stop_requested.is_set():
                    self._flush_activity(current)
                    if self._changed.is_set():
                        self._changed.clear()
                        self._send(current, self._snapshot("state"))
                    if time.monotonic() >= next_heartbeat:
                        self._send(current, {"type": "heartbeat"})
                        next_heartbeat = time.monotonic() + self.heartbeat_interval
                    try:
                        chunk = current.recv(4096)
                    except TimeoutError:
                        continue
                    if not chunk:
                        break
                    buffer.extend(chunk)
                    while b"\n" in buffer:
                        line, _, rest = buffer.partition(b"\n")
                        buffer = bytearray(rest)
                        if len(line) > MAX_COMMAND_BYTES:
                            raise ValueError("observer command too large")
                        command = json.loads(line.decode("utf-8"))
                        if self._handle_command(current, command):
                            return
                    if len(buffer) > MAX_COMMAND_BYTES:
                        raise ValueError("observer command too large")
            except (OSError, ValueError, UnicodeError):
                logger.debug("observer unavailable; reconnecting", exc_info=True)
            finally:
                with self._lock:
                    self._socket = None
                if current is not None:
                    try:
                        current.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    current.close()
            if self._stop.wait(delay):
                break
            delay = min(delay * 2, 5)

    def close(self):
        self._stop.set()
        with self._lock:
            sock = self._socket
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=2)
