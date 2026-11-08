"""Serialized explicit-submission connections with no execution retries."""
import socket
import threading
import uuid

from .executor import positive_timeout
from .framing import ProtocolError, read_message, write_message
from .messages import Hello, HelloAck, ExecuteRequest, ExecuteResponse, InfectionRequest, InfectionAck, PingRequest, PingAck
from .transport import DeadlineStream
from .validation import endpoint, identity


class Client:
    """One outstanding request; failures invalidate the stream until connect()."""

    def __init__(self, host, port, node_id, timeout=10, on_activity=None):
        self.address = endpoint(host, port)
        self.node_id = identity(node_id)
        self.timeout = positive_timeout(timeout)
        self._lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._stream = None
        self._pending_stream = None
        self._peer_id = None
        self._generation = 0
        self.on_activity = on_activity

    def _activity(self, event, request_id, peer_id, **details):
        if self.on_activity is not None:
            try:
                self.on_activity({'event': event, 'request_id': request_id,
                                  'peer_id': peer_id, **details})
            except Exception:
                pass  # Reporting must not alter peer execution.

    def connect(self):
        """Explicitly open a fresh connection and register this client's identity."""
        with self._lock:
            self.close()
            with self._state_lock:
                generation = self._generation
            sock = socket.create_connection(self.address, timeout=self.timeout)
            try:
                with self._state_lock:
                    if generation != self._generation:
                        raise ConnectionError('connection closed during setup')
                    stream = DeadlineStream(sock, self.timeout)
                    self._pending_stream = stream
            except (OSError, ValueError):
                sock.close()
                raise
            try:
                write_message(stream, Hello(self.node_id))
                ack = read_message(stream)
                if not isinstance(ack, HelloAck) or ack.node_id == self.node_id:
                    raise ProtocolError('invalid server identity or handshake')
                with self._state_lock:
                    if generation != self._generation:
                        raise ConnectionError('connection closed during handshake')
                    self._pending_stream = None
                    self._stream, self._peer_id = stream, ack.node_id
                return ack
            except (OSError, ValueError) as error:
                with self._state_lock:
                    cancelled = generation != self._generation
                    owns_stream = self._pending_stream is stream
                    if owns_stream:
                        self._pending_stream = None
                if owns_stream:
                    stream.close()
                if cancelled:
                    raise ConnectionError('connection closed during handshake') from error
                raise

    def send_code(self, source):
        """Submit once; transport failures leave the execution outcome uncertain."""
        if not isinstance(source, str):
            raise ValueError('source must be a string')
        with self._lock:
            with self._state_lock:
                stream, peer_id = self._stream, self._peer_id
            if stream is None:
                raise ConnectionError('connect explicitly before submitting work')
            request_id = uuid.uuid4().hex
            try:
                stream.reset(self.timeout)
                write_message(stream, ExecuteRequest(request_id, self.node_id, source))
                self._activity('sent', request_id, peer_id, kind='code', source_preview=source[:200],
                               source_truncated=len(source) > 200)
                response = read_message(stream)
                if not isinstance(response, ExecuteResponse):
                    raise ProtocolError('expected execution response')
                if response.request_id != request_id or response.node_id != peer_id:
                    raise ProtocolError('response correlation mismatch')
                self._activity('response', request_id, peer_id, kind='code', status=response.status)
                return response
            except (OSError, ProtocolError):
                self.close()
                raise

    def send_infection(self):
        """Explicitly notify this peer of infection and await its acknowledgement."""
        with self._lock:
            with self._state_lock:
                stream, peer_id = self._stream, self._peer_id
            if stream is None:
                raise ConnectionError('connect explicitly before submitting work')
            request_id = uuid.uuid4().hex
            try:
                stream.reset(self.timeout)
                write_message(stream, InfectionRequest(request_id, self.node_id))
                self._activity('sent', request_id, peer_id, kind='infection')
                response = read_message(stream)
                if not isinstance(response, InfectionAck) or response.request_id != request_id or response.node_id != peer_id:
                    raise ProtocolError('infection acknowledgement mismatch')
                self._activity('response', request_id, peer_id, kind='infection', status='success')
                return response
            except (OSError, ProtocolError):
                self.close()
                raise

    def ping(self):
        """Check a connected peer without executing code or mutating health."""
        with self._lock:
            with self._state_lock:
                stream, peer_id = self._stream, self._peer_id
            if stream is None:
                raise ConnectionError('connect explicitly before pinging')
            request_id = uuid.uuid4().hex
            try:
                stream.reset(self.timeout)
                write_message(stream, PingRequest(request_id, self.node_id))
                response = read_message(stream)
                if not isinstance(response, PingAck) or response.request_id != request_id or response.node_id != peer_id:
                    raise ProtocolError('ping acknowledgement mismatch')
                return response
            except (OSError, ProtocolError):
                self.close()
                raise

    def close(self):
        """Close established and pending handshake transports without waiting for a reply."""
        with self._state_lock:
            self._generation += 1
            stream, self._stream = self._stream, None
            pending, self._pending_stream = self._pending_stream, None
            self._peer_id = None
        if pending is not None:
            pending.close()
        if stream is not None:
            stream.close()
