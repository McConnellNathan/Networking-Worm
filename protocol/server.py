"""Bounded loopback server; identities are admission labels, not credentials."""
import logging
import socket
import threading
import time

from .executor import ExecutionManager, execute_code, positive_timeout
from .framing import ProtocolError, read_message, write_message
from .messages import Hello, HelloAck, ExecuteRequest, ExecuteResponse, InfectionRequest, InfectionAck, PingRequest, PingAck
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

    def __init__(self, node_id, host='127.0.0.1', port=6000,
                 allowed_node_ids=(), *, max_clients=16, handshake_timeout=2,
                 socket_timeout=10, execution_timeout=5, cleanup_timeout=2,
                 shutdown_timeout=4, on_infection=None, on_activity=None):
        self.node_id = identity(node_id)
        self.address = endpoint(host, port, allow_zero=True)
        self.allowed_node_ids = frozenset(identity(item) for item in allowed_node_ids)
        if type(max_clients) is not int or max_clients < 1:
            raise ValueError('max_clients must be positive')
        self.max_clients = max_clients
        self.handshake_timeout = positive_timeout(handshake_timeout)
        self.socket_timeout = positive_timeout(socket_timeout)
        self.execution_timeout = positive_timeout(execution_timeout)
        self.shutdown_timeout = positive_timeout(shutdown_timeout)
        self._executor = ExecutionManager(cleanup_timeout)
        self.on_infection = on_infection
        self.on_activity = on_activity
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._connections = set()
        self._handlers = set()
        self._listener = None
        self._accept_thread = None

    def _activity(self, event, request, peer_id, **details):
        if self.on_activity is not None:
            try:
                self.on_activity({'event': event, 'request_id': request.request_id,
                                  'peer_id': peer_id, **details})
            except Exception:
                pass

    def start(self):
        """Bind synchronously; return only once the listener is ready."""
        with self._lock:
            if self._closed.is_set():
                raise RuntimeError('server is closed')
            if self._listener is not None:
                return
            family = socket.AF_INET6 if ':' in self.address[0] else socket.AF_INET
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
            except socket.timeout:
                continue
            except OSError:
                return
            with self._lock:
                if self._closed.is_set() or len(self._connections) >= self.max_clients:
                    _close_socket(connection)
                    continue
                self._connections.add(connection)
                handler = threading.Thread(target=self._handle, args=(connection, peer_address), daemon=True)
                self._handlers.add(handler)
                try:
                    handler.start()
                except RuntimeError:
                    self._handlers.discard(handler)
                    self._connections.discard(connection)
                    _close_socket(connection)
                    logger.exception('could not start connection handler')

    def _handle(self, connection, peer_address):
        stream = None
        try:
            stream = DeadlineStream(connection, self.handshake_timeout)
            hello = read_message(stream)
            if not isinstance(hello, Hello) or hello.node_id not in self.allowed_node_ids or hello.node_id == self.node_id:
                raise ProtocolError('identity not admitted')
            logger.debug('registered %s from %s', hello.node_id, peer_address[0])
            write_message(stream, HelloAck(self.node_id))
            while not self._closed.is_set():
                stream.reset(self.socket_timeout)
                request = read_message(stream)
                if request is None:
                    break
                if not isinstance(request, (ExecuteRequest, InfectionRequest, PingRequest)) or request.node_id != hello.node_id:
                    raise ProtocolError('request identity mismatch')
                if isinstance(request, PingRequest):
                    stream.reset(self.socket_timeout)
                    write_message(stream, PingAck(request.request_id, self.node_id))
                    continue
                if isinstance(request, InfectionRequest):
                    self._activity('received', request, hello.node_id, kind='infection')
                    if self.on_infection is not None:
                        self.on_infection(hello.node_id)
                    stream.reset(self.socket_timeout)
                    write_message(stream, InfectionAck(request.request_id, self.node_id))
                    self._activity('completion', request, hello.node_id, kind='infection', status='success')
                    continue
                self._activity('received', request, hello.node_id, kind='code',
                               source_preview=request.code_block[:200],
                               source_truncated=len(request.code_block) > 200)
                result = execute_code(request.code_block, timeout=self.execution_timeout,
                                      manager=self._executor,
                                      on_slow=lambda elapsed: self._activity('slow-request', request,
                                          hello.node_id, kind='code', elapsed=elapsed))
                completion = {'kind': 'code', 'status': result.status}
                if result.error:
                    completion['error'] = result.error
                for name in ('stdout', 'stderr'):
                    value = getattr(result, name)
                    if value:
                        completion[name] = value
                        completion[name + '_truncated'] = getattr(result, name + '_truncated')
                self._activity('completion', request, hello.node_id, **completion)
                stream.reset(self.socket_timeout)
                write_message(stream, ExecuteResponse(request.request_id, self.node_id, result.status, result.error))
        except (OSError, ProtocolError):
            logger.debug('connection closed or rejected', exc_info=True)
        finally:
            if stream is not None:
                stream.close()
            else:
                _close_socket(connection)
            with self._lock:
                self._connections.discard(connection)
                self._handlers.discard(threading.current_thread())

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
