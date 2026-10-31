"""Serialized explicit-submission connections with no execution retries."""
import socket
import threading
import uuid

from .executor import positive_timeout
from .framing import ProtocolError, read_message, write_message
from .messages import Hello, HelloAck, ExecuteRequest, ExecuteResponse, InfectionRequest, InfectionAck
from .transport import DeadlineStream
from .validation import endpoint, identity


class Client:
    """One outstanding request; failures invalidate the stream until connect()."""

    def __init__(self, host, port, node_id, timeout=10):
        self.address = endpoint(host, port)
        self.node_id = identity(node_id)
        self.timeout = positive_timeout(timeout)
        self._lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._stream = None
        self._peer_id = None
        self._generation = 0

    def connect(self):
        """Explicitly open a fresh connection and register this client's identity."""
        with self._lock:
            self.close()
            with self._state_lock:
                generation = self._generation
            sock = socket.create_connection(self.address, timeout=self.timeout)
            try:
                stream = DeadlineStream(sock, self.timeout)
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
                    self._stream, self._peer_id = stream, ack.node_id
                return ack
            except (OSError, ProtocolError):
                stream.close()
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
                response = read_message(stream)
                if not isinstance(response, ExecuteResponse):
                    raise ProtocolError('expected execution response')
                if response.request_id != request_id or response.node_id != peer_id:
                    raise ProtocolError('response correlation mismatch')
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
                response = read_message(stream)
                if not isinstance(response, InfectionAck) or response.request_id != request_id or response.node_id != peer_id:
                    raise ProtocolError('infection acknowledgement mismatch')
                return response
            except (OSError, ProtocolError):
                self.close()
                raise

    def close(self):
        """Idempotently close the transport, interrupting a pending response."""
        with self._state_lock:
            self._generation += 1
            stream, self._stream = self._stream, None
            self._peer_id = None
        if stream is not None:
            stream.close()
