"""Best-effort, bidirectional observer reporting on a loopback connection."""
import json
import logging
import socket
import threading
import time
import uuid

from .validation import endpoint

logger = logging.getLogger(__name__)
MAX_COMMAND_BYTES = 64 * 1024


class ObserverReporter:
    """Report snapshots and acknowledge experiment controls without forwarding code."""

    def __init__(self, node, address, *, heartbeat_interval=2, retry_delay=.2):
        self.node = node
        self.address = endpoint(*address)
        if heartbeat_interval <= 0 or retry_delay <= 0:
            raise ValueError('observer timing must be positive')
        self.heartbeat_interval = heartbeat_interval
        self.retry_delay = retry_delay
        self.instance_id = uuid.uuid4().hex
        self._changed = threading.Event()
        self._stop = threading.Event()
        self._socket = None
        self._lock = threading.Lock()
        self._thread = None
        self.run_id = None

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()

    def changed(self):
        self._changed.set()

    def _snapshot(self, kind):
        return {
            'type': kind,
            'node_id': self.node.node_id,
            'instance_id': self.instance_id,
            'health': self.node.health,
            'peers': self.node.connected_peer_ids(),
        }

    @staticmethod
    def _send(sock, value):
        sock.sendall((json.dumps(value, separators=(',', ':')) + '\n').encode('utf-8'))

    def _handle_command(self, sock, command):
        if not isinstance(command, dict) or not isinstance(command.get('run_id'), str) or not command['run_id']:
            raise ValueError('invalid observer command')
        kind, run_id = command.get('type'), command['run_id']
        if kind == 'start_run':
            accepted = self.run_id is None or self.run_id == run_id
            if accepted:
                self.run_id = run_id
            self._send(sock, {'type': 'start_ack', 'run_id': run_id, 'accepted': accepted})
        elif kind == 'terminate':
            self._send(sock, {'type': 'terminate_ack', 'run_id': run_id})
            if self.run_id is None or self.run_id == run_id:
                self.node.request_stop()
                return True
        else:
            raise ValueError('unknown observer command')
        return False

    def _run(self):
        delay = self.retry_delay
        while not self._stop.is_set() and not self.node.stop_requested.is_set():
            current = None
            try:
                current = socket.create_connection(self.address, timeout=1)
                current.settimeout(.2)
                with self._lock:
                    self._socket = current
                self._changed.clear()
                self._send(current, self._snapshot('register'))
                delay = self.retry_delay
                buffer = bytearray()
                next_heartbeat = time.monotonic() + self.heartbeat_interval
                while not self._stop.is_set() and not self.node.stop_requested.is_set():
                    if self._changed.is_set():
                        self._changed.clear()
                        self._send(current, self._snapshot('state'))
                    if time.monotonic() >= next_heartbeat:
                        self._send(current, {'type': 'heartbeat'})
                        next_heartbeat = time.monotonic() + self.heartbeat_interval
                    try:
                        chunk = current.recv(4096)
                    except socket.timeout:
                        continue
                    if not chunk:
                        break
                    buffer.extend(chunk)
                    while b'\n' in buffer:
                        line, _, rest = buffer.partition(b'\n')
                        buffer = bytearray(rest)
                        if len(line) > MAX_COMMAND_BYTES:
                            raise ValueError('observer command too large')
                        command = json.loads(line.decode('utf-8'))
                        if self._handle_command(current, command):
                            return
                    if len(buffer) > MAX_COMMAND_BYTES:
                        raise ValueError('observer command too large')
            except (OSError, ValueError, UnicodeError):
                logger.debug('observer unavailable; reconnecting', exc_info=True)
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
