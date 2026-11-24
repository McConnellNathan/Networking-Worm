"""Serialized explicit-submission connections with no execution retries."""

import base64
import hashlib
import socket
import threading
import time
import uuid
from pathlib import Path

from .artifacts import (
    CHUNK_BYTES,
    MAX_ARTIFACT_BYTES,
    STAGING_TIMEOUT,
    TRANSFER_TIMEOUT,
    validate_artifact,
)
from .executor import positive_timeout
from .framing import ProtocolError, read_message, write_message
from .messages import (
    ArtifactAccept,
    ArtifactAck,
    ArtifactChunk,
    ArtifactCommit,
    ArtifactOffer,
    BackgroundAck,
    BackgroundMessage,
    ExecuteRequest,
    ExecuteResponse,
    Hello,
    HelloAck,
    InfectionAck,
    InfectionRequest,
    PingAck,
    PingRequest,
)
from .transport import DeadlineStream
from .validation import endpoint, identity


class Client:
    """One outstanding request; failures invalidate the stream until connect()."""

    def __init__(
        self, host, port, node_id, timeout=10, on_activity=None, trusted_context=None
    ):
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
        self.trusted_context = trusted_context
        if trusted_context is not None and trusted_context.node_id != self.node_id:
            raise ValueError("trusted context node mismatch")
        self._pending_socket = None
        self._staged = None

    def send_artifact(self, path, kind):
        """Transfer approved bytes without executing them; return verified acknowledgement."""
        with self._lock:
            stream, peer_id = self._connection()
            self._check_staged()
            context = self._authorized_connection(stream, peer_id)
            with Path(path).open("rb") as source:
                data = source.read(MAX_ARTIFACT_BYTES + 1)
            if not 0 < len(data) <= MAX_ARTIFACT_BYTES:
                raise ValueError("invalid artifact size")
            digest = hashlib.sha256(data).hexdigest()
            context.authorize(
                peer_id, context.run_id, digest, context.runtime.fingerprint
            )
            validate_artifact(path, kind, context.runtime)
            request_id = uuid.uuid4().hex
            offer = ArtifactOffer(
                request_id,
                self.node_id,
                context.run_id,
                kind,
                len(data),
                digest,
                context.runtime.fingerprint,
            )
            details = dict(
                kind="artifact",
                artifact_kind=kind,
                digest_prefix=digest[:12],
                size=len(data),
                transfer_id=request_id,
            )
            try:
                # One absolute deadline: neither chunks nor acknowledgement reset it.
                stream.reset(TRANSFER_TIMEOUT)
                write_message(stream, offer)
                self._activity("sent", request_id, peer_id, stage="transfer", **details)
                accepted = read_message(stream)
                self._correlate(accepted, ArtifactAccept, request_id, peer_id)
                for sequence, offset in enumerate(range(0, len(data), CHUNK_BYTES)):
                    encoded = base64.b64encode(
                        data[offset : offset + CHUNK_BYTES]
                    ).decode("ascii")
                    write_message(
                        stream,
                        ArtifactChunk(request_id, self.node_id, sequence, encoded),
                    )
                write_message(stream, ArtifactCommit(request_id, self.node_id))
                ack = read_message(stream)
                self._correlate(ack, ArtifactAck, request_id, peer_id)
                if ack.digest != digest:
                    raise ProtocolError("artifact acknowledgement digest mismatch")
                with self._state_lock:
                    if stream is not self._stream:
                        raise ConnectionError("connection closed during transfer")
                    self._staged = (digest, time.monotonic() + STAGING_TIMEOUT, details)
                self._activity(
                    "response",
                    request_id,
                    peer_id,
                    stage="verification",
                    status="success",
                    **details,
                )
                return ack
            except (OSError, ProtocolError):
                self.close()
                raise

    def execute_artifact(self, digest):
        """Explicitly consume this connection's staged artifact, without retry."""
        with self._lock:
            stream, peer_id = self._connection()
            context = self._authorized_connection(stream, peer_id)
            staged = self._check_staged(allow=True)
            if staged is None or staged[0] != digest:
                raise ValueError("digest is not staged on this connection")
            context.authorize(
                peer_id, context.run_id, digest, context.runtime.fingerprint
            )
            details = staged[2]
            with self._state_lock:
                if stream is not self._stream:
                    raise ConnectionError("connection closed before execution")
                self._staged = None  # An uncertain result is never retried.
            request_id = uuid.uuid4().hex
            try:
                stream.reset(self.timeout)
                write_message(
                    stream,
                    ExecuteRequest(request_id, self.node_id, digest, context.run_id),
                )
                self._activity(
                    "sent", request_id, peer_id, stage="execution", **details
                )
                response = read_message(stream)
                self._correlate(response, ExecuteResponse, request_id, peer_id)
                self._activity(
                    "response",
                    request_id,
                    peer_id,
                    stage="execution",
                    status=response.status,
                    **details,
                )
                return response
            except (OSError, ProtocolError):
                self.close()
                raise

    def _connection(self):
        with self._state_lock:
            stream, peer_id = self._stream, self._peer_id
        if stream is None:
            raise ConnectionError("connect explicitly before submitting work")
        return stream, peer_id

    def _authorized_connection(self, stream, peer_id):
        context = self.trusted_context
        if context is None:
            raise PermissionError("trusted artifact context required")
        context.authenticate(stream.sock, peer_id, context.expected_peer(self.address))
        return context

    def _check_staged(self, *, allow=False):
        # close() can run without the request lock; snapshot before examining it.
        with self._state_lock:
            staged = self._staged
        if staged is not None:
            if time.monotonic() >= staged[1]:
                self.close()
                raise ConnectionError("staged artifact expired; reconnect explicitly")
            if not allow:
                raise ValueError("execute the staged artifact before other requests")
        return staged

    @staticmethod
    def _correlate(response, record_type, request_id, peer_id):
        if (
            not isinstance(response, record_type)
            or response.request_id != request_id
            or response.node_id != peer_id
        ):
            raise ProtocolError("response correlation mismatch")

    def _activity(self, event, request_id, peer_id, **details):
        if self.on_activity is not None:
            try:
                self.on_activity(
                    {
                        "event": event,
                        "request_id": request_id,
                        "peer_id": peer_id,
                        **details,
                    }
                )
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
                        raise ConnectionError("connection closed during setup")
                    if self.trusted_context is not None:
                        self.trusted_context.check_tls()
                        expected = self.trusted_context.expected_peer(self.address)
                        sock = self.trusted_context.client_tls.wrap_socket(
                            sock,
                            server_hostname=expected,
                            do_handshake_on_connect=False,
                        )
                        self._pending_socket = sock
                if self.trusted_context is not None:
                    sock.settimeout(self.timeout)
                    sock.do_handshake()
                with self._state_lock:
                    if generation != self._generation:
                        raise ConnectionError("connection closed during TLS handshake")
                    self._pending_socket = None
                    stream = DeadlineStream(sock, self.timeout)
                    self._pending_stream = stream
            except (OSError, ValueError):
                with self._state_lock:
                    self._pending_socket = None
                sock.close()
                raise
            try:
                write_message(stream, Hello(self.node_id))
                ack = read_message(stream)
                if not isinstance(ack, HelloAck) or ack.node_id == self.node_id:
                    raise ProtocolError("invalid server identity or handshake")
                if self.trusted_context is not None:
                    self.trusted_context.authenticate(sock, ack.node_id, expected)
                with self._state_lock:
                    if generation != self._generation:
                        raise ConnectionError("connection closed during handshake")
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
                    raise ConnectionError(
                        "connection closed during handshake"
                    ) from error
                raise

    def send_infection(self, service=None):
        """Explicitly notify this peer of infection and await its acknowledgement.

        ``service`` is the service this infection targets; the receiver stays
        healthy unless it runs it. None targets everything (the link-era default).
        """
        with self._lock:
            self._check_staged()
            with self._state_lock:
                stream, peer_id = self._stream, self._peer_id
            if stream is None:
                raise ConnectionError("connect explicitly before submitting work")
            request_id = uuid.uuid4().hex
            try:
                stream.reset(self.timeout)
                write_message(stream, InfectionRequest(request_id, self.node_id, service))
                self._activity("sent", request_id, peer_id, kind="infection")
                response = read_message(stream)
                if (
                    not isinstance(response, InfectionAck)
                    or response.request_id != request_id
                    or response.node_id != peer_id
                ):
                    raise ProtocolError("infection acknowledgement mismatch")
                self._activity(
                    "response", request_id, peer_id, kind="infection", status="success"
                )
                return response
            except (OSError, ProtocolError):
                self.close()
                raise

    def send_background(self, text):
        """Send one background message and await its acknowledgement.

        The peer only records it: it never changes health and is never executed.
        """
        with self._lock:
            self._check_staged()
            with self._state_lock:
                stream, peer_id = self._stream, self._peer_id
            if stream is None:
                raise ConnectionError("connect explicitly before submitting work")
            message_id = uuid.uuid4().hex
            try:
                stream.reset(self.timeout)
                write_message(stream, BackgroundMessage(message_id, self.node_id, text))
                self._activity("sent", message_id, peer_id, kind="background", text=text)
                response = read_message(stream)
                if (
                    not isinstance(response, BackgroundAck)
                    or response.message_id != message_id
                    or response.node_id != peer_id
                ):
                    raise ProtocolError("background acknowledgement mismatch")
                return response
            except (OSError, ProtocolError):
                self.close()
                raise

    def ping(self):
        """Check a connected peer without executing code or mutating health."""
        with self._lock:
            if self._check_staged(allow=True) is not None:
                return None  # Health monitoring defers without marking a peer offline.
            with self._state_lock:
                stream, peer_id = self._stream, self._peer_id
            if stream is None:
                raise ConnectionError("connect explicitly before pinging")
            request_id = uuid.uuid4().hex
            try:
                stream.reset(self.timeout)
                write_message(stream, PingRequest(request_id, self.node_id))
                response = read_message(stream)
                if (
                    not isinstance(response, PingAck)
                    or response.request_id != request_id
                    or response.node_id != peer_id
                ):
                    raise ProtocolError("ping acknowledgement mismatch")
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
            pending_socket, self._pending_socket = self._pending_socket, None
            self._peer_id = None
            self._staged = None
        if pending_socket is not None:
            try:
                pending_socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            pending_socket.close()
        if pending is not None:
            pending.close()
        if stream is not None:
            stream.close()
