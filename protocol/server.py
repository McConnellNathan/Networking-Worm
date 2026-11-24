"""Bounded peer server with controller-gated artifact transfer and execution."""

import base64
import logging
import socket
import threading
import time

from .artifacts import TRANSFER_TIMEOUT, StagedArtifact
from .executor import ExecutionManager, execute_artifact, positive_timeout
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

logger = logging.getLogger(__name__)


def _close_socket(sock):
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    sock.close()


class Server:
    """Serve sequential requests per connection with bounded concurrent handlers."""

    def __init__(
        self,
        node_id,
        host="127.0.0.1",
        port=6000,
        allowed_node_ids=(),
        *,
        max_clients=16,
        handshake_timeout=2,
        socket_timeout=10,
        execution_timeout=5,
        cleanup_timeout=2,
        shutdown_timeout=4,
        on_infection=None,
        on_activity=None,
        trusted_context=None,
    ):
        self.node_id = identity(node_id)
        self.address = endpoint(host, port, allow_zero=True)
        self.allowed_node_ids = frozenset(identity(item) for item in allowed_node_ids)
        if type(max_clients) is not int or max_clients < 1:
            raise ValueError("max_clients must be positive")
        self.max_clients = max_clients
        self.handshake_timeout = positive_timeout(handshake_timeout)
        self.socket_timeout = positive_timeout(socket_timeout)
        self.execution_timeout = positive_timeout(execution_timeout)
        self.shutdown_timeout = positive_timeout(shutdown_timeout)
        self._executor = ExecutionManager(cleanup_timeout)
        self.on_infection = on_infection
        self.on_activity = on_activity
        self.trusted_context = trusted_context
        if trusted_context is not None and trusted_context.node_id != self.node_id:
            raise ValueError("trusted context node mismatch")
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._connections = set()
        self._handlers = set()
        self._listener = None
        self._accept_thread = None

    def _activity(self, event, request, peer_id, **details):
        if self.on_activity is not None:
            try:
                self.on_activity(
                    {
                        "event": event,
                        "request_id": request.request_id,
                        "peer_id": peer_id,
                        **details,
                    }
                )
            except Exception:
                pass

    def _background_activity(self, message, peer_id):
        if self.on_activity is not None:
            try:
                self.on_activity(
                    {
                        "event": "received",
                        "kind": "background",
                        "request_id": message.message_id,
                        "peer_id": peer_id,
                        "text": message.text,
                    }
                )
            except Exception:
                pass

    def start(self):
        """Bind synchronously; return only once the listener is ready."""
        with self._lock:
            if self._closed.is_set():
                raise RuntimeError("server is closed")
            if self._listener is not None:
                return
            family = socket.AF_INET6 if ":" in self.address[0] else socket.AF_INET
            listener = socket.socket(family, socket.SOCK_STREAM)
            try:
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                listener.bind(self.address)
                listener.listen(self.max_clients)
                listener.settimeout(0.2)
                self.address = listener.getsockname()[:2]
                self._listener = listener
                self._accept_thread = threading.Thread(target=self._accept, daemon=True)
                self._accept_thread.start()
            except (OSError, RuntimeError):
                listener.close()
                self._listener = None
                self._accept_thread = None
                raise

    def _accept(self):
        while not self._closed.is_set():
            try:
                connection, peer_address = self._listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            with self._lock:
                if self._closed.is_set() or len(self._connections) >= self.max_clients:
                    _close_socket(connection)
                    continue
                self._connections.add(connection)
                handler = threading.Thread(
                    target=self._handle, args=(connection, peer_address), daemon=True
                )
                self._handlers.add(handler)
                try:
                    handler.start()
                except RuntimeError:
                    self._handlers.discard(handler)
                    self._connections.discard(connection)
                    _close_socket(connection)
                    logger.exception("could not start connection handler")

    def _handle(self, connection, peer_address):
        stream = None
        staged = None
        pending_offer = None
        try:
            context = self.trusted_context
            handshake_deadline = time.monotonic() + self.handshake_timeout
            if context is not None:
                context.check_tls()
                # Track the wrapped socket before blocking in TLS so close owns it.
                with self._lock:
                    original = connection
                    connection = context.server_tls.wrap_socket(
                        connection, server_side=True, do_handshake_on_connect=False
                    )
                    self._connections.discard(original)
                    self._connections.add(connection)
                    if self._closed.is_set():
                        raise ConnectionError("server closed during TLS setup")
                connection.settimeout(max(0.001, handshake_deadline - time.monotonic()))
                connection.do_handshake()
            stream = DeadlineStream(connection, self.handshake_timeout)
            stream.deadline = handshake_deadline
            hello = read_message(stream)
            if (
                not isinstance(hello, Hello)
                or hello.node_id not in self.allowed_node_ids
                or hello.node_id == self.node_id
            ):
                raise ProtocolError("identity not admitted")
            if context is not None:
                context.authenticate(connection, hello.node_id)
            logger.debug("registered %s from %s", hello.node_id, peer_address[0])
            write_message(stream, HelloAck(self.node_id))
            while not self._closed.is_set():
                if staged is None:
                    stream.reset(
                        TRANSFER_TIMEOUT if context is not None else self.socket_timeout
                    )
                else:
                    stream.deadline = staged.expires
                request = read_message(stream)
                if request is None:
                    break
                if (
                    not isinstance(
                        request,
                        (
                            ArtifactOffer,
                            BackgroundMessage,
                            ExecuteRequest,
                            InfectionRequest,
                            PingRequest,
                        ),
                    )
                    or request.node_id != hello.node_id
                ):
                    raise ProtocolError("request identity mismatch")
                if staged is not None and not isinstance(request, ExecuteRequest):
                    raise ProtocolError("staged artifact must be executed next")
                if isinstance(request, ArtifactOffer):
                    pending_offer = request
                    if context is None:
                        raise PermissionError("trusted artifact context required")
                    context.authenticate(connection, hello.node_id)
                    context.authorize(
                        hello.node_id, request.run_id, request.digest, request.runtime
                    )
                    context.runtime.verify_local(request.kind)
                    staged = StagedArtifact(request)
                    pending_offer = None
                    details = self._artifact_details(request)
                    self._activity(
                        "received", request, hello.node_id, stage="transfer", **details
                    )
                    # Offer parsing has its own bounded frame deadline. Idle time
                    # before the offer must not reduce the accepted transfer budget.
                    stream.reset(TRANSFER_TIMEOUT)
                    write_message(
                        stream, ArtifactAccept(request.request_id, self.node_id)
                    )
                    while True:
                        part = read_message(stream)
                        if (
                            not isinstance(part, (ArtifactChunk, ArtifactCommit))
                            or part.request_id != request.request_id
                            or part.node_id != hello.node_id
                        ):
                            raise ProtocolError(
                                "artifact transfer correlation mismatch"
                            )
                        if isinstance(part, ArtifactCommit):
                            break
                        staged.append(
                            part.sequence, base64.b64decode(part.data, validate=True)
                        )
                    staged.verify(context.runtime)
                    write_message(
                        stream,
                        ArtifactAck(request.request_id, self.node_id, request.digest),
                    )
                    self._activity(
                        "completion",
                        request,
                        hello.node_id,
                        stage="verification",
                        status="success",
                        **details,
                    )
                    continue
                if isinstance(request, PingRequest):
                    stream.reset(self.socket_timeout)
                    write_message(stream, PingAck(request.request_id, self.node_id))
                    continue
                if isinstance(request, BackgroundMessage):
                    # Reported to the observer only: no health change, nothing written to disk.
                    self._background_activity(request, hello.node_id)
                    stream.reset(self.socket_timeout)
                    write_message(
                        stream, BackgroundAck(request.message_id, self.node_id)
                    )
                    continue
                if isinstance(request, InfectionRequest):
                    self._activity("received", request, hello.node_id, kind="infection")
                    accepted = True
                    if self.on_infection is not None:
                        accepted = self.on_infection(hello.node_id, request.service)
                    stream.reset(self.socket_timeout)
                    write_message(
                        stream, InfectionAck(request.request_id, self.node_id)
                    )
                    # "failure" means the receiver was reachable but not
                    # vulnerable to this service -- contained at the host, not
                    # the network. The ack is still sent: the transport succeeded.
                    self._activity(
                        "completion",
                        request,
                        hello.node_id,
                        kind="infection",
                        status="success" if accepted else "failure",
                    )
                    continue
                if context is None or staged is None:
                    raise ProtocolError("no verified artifact staged")
                context.authenticate(connection, hello.node_id)
                staged.recheck(context, hello.node_id, request.digest, request.run_id)
                details = self._artifact_details(staged.offer)
                self._activity(
                    "received", request, hello.node_id, stage="execution", **details
                )
                result = execute_artifact(
                    staged.path,
                    staged.offer.kind,
                    context.runtime,
                    timeout=self.execution_timeout,
                    manager=self._executor,
                    on_slow=lambda elapsed: self._activity(
                        "slow-request",
                        request,
                        hello.node_id,
                        stage="execution",
                        elapsed=elapsed,
                        **details,
                    ),
                )
                staged.close()
                staged = None
                completion = {**details, "stage": "execution", "status": result.status}
                if result.error:
                    completion["error"] = (
                        result.error
                        if result.error in ("launch failed", "execution timed out")
                        else "execution failed"
                    )
                for name in ("stdout", "stderr"):
                    value = getattr(result, name)
                    if value:
                        completion[name] = value
                        completion[name + "_truncated"] = getattr(
                            result, name + "_truncated"
                        )
                self._activity("completion", request, hello.node_id, **completion)
                stream.reset(self.socket_timeout)
                write_message(
                    stream,
                    ExecuteResponse(
                        request.request_id, self.node_id, result.status, result.error
                    ),
                )
        except (OSError, ValueError):
            failed_offer = staged.offer if staged is not None else pending_offer
            if failed_offer is not None:
                self._activity(
                    "completion",
                    failed_offer,
                    failed_offer.node_id,
                    stage="execution"
                    if staged is not None and staged.expires is not None
                    else "verification",
                    status="failure",
                    **self._artifact_details(failed_offer),
                )
            # Do not include raw OS exceptions: they can name private staging paths.
            logger.debug("connection closed or rejected")
        finally:
            try:
                if staged is not None:
                    staged.close()
            except OSError:
                logger.debug("artifact cleanup failed")
            finally:
                try:
                    if stream is not None:
                        stream.close()
                    else:
                        _close_socket(connection)
                except OSError:
                    logger.debug("transport cleanup failed")
                finally:
                    # Disk and socket failures must never reserve admission
                    # capacity after this handler has finished.
                    with self._lock:
                        self._connections.discard(connection)
                        self._handlers.discard(threading.current_thread())

    @staticmethod
    def _artifact_details(offer):
        """Project scalar metadata; raw offer/chunk records never reach observers."""
        return dict(
            kind="artifact",
            artifact_kind=offer.kind,
            size=offer.size,
            digest_prefix=offer.digest[:12],
            transfer_id=offer.request_id,
        )

    def close(self):
        """Stop admission, interrupt sockets, stop workers, and join handlers."""
        with self._lock:
            self._closed.set()
            listener = self._listener
            connections = tuple(self._connections)
            handlers = tuple(self._handlers)
            accept_thread = self._accept_thread
        if listener is not None:
            _close_socket(listener)
        for connection in connections:
            _close_socket(connection)
        self._executor.close()
        deadline = time.monotonic() + self.shutdown_timeout
        for thread in (*handlers, accept_thread):
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout=max(0, deadline - time.monotonic()))
