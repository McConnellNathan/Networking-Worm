"""Loopback messaging node. Startup connects peers; only explicit calls submit work."""
import argparse
from contextlib import contextmanager
import logging
import signal
import threading

from protocol.client import Client
from protocol.examples import EXAMPLES
from protocol.framing import ProtocolError
from protocol.server import Server
from protocol.observer_client import ObserverReporter
from protocol.validation import endpoint, identity
from protocol.executor import positive_timeout

logger = logging.getLogger(__name__)


class Node:
    """Own one listener and one client per configured peer; expose peer failures."""

    def __init__(self, node_id, peers=(), *, host='127.0.0.1', port=6000,
                 allowed_node_ids=(), client_timeout=10, observer=None, **server_options):
        self.node_id = identity(node_id)
        local = endpoint(host, port, allow_zero=True)
        self.peers = tuple(endpoint(*peer) for peer in peers)
        if len(set(self.peers)) != len(self.peers):
            raise ValueError('duplicate peer endpoint')
        if local in self.peers:
            raise ValueError('self connection')
        admitted = frozenset(identity(value) for value in allowed_node_ids)
        self.client_timeout = positive_timeout(client_timeout)
        self.health = 'healthy'
        self.stop_requested = threading.Event()
        self._reporter = ObserverReporter(self, observer) if observer is not None else None
        self.server = Server(self.node_id, host=local[0], port=local[1], allowed_node_ids=admitted,
                             on_infection=self._infect,
                             on_activity=self._reporter.activity if self._reporter else None,
                             **server_options)
        self.clients = {}
        self.peer_errors = {}
        self._started = False
        self._closed = False
        self._state_lock = threading.RLock()
        self._pending_clients = set()
        self._peer_monitor_stop = threading.Event()
        self._peer_monitor = None
        self._peer_interval = 3.0

    def start(self):
        """Listen before connecting; shutdown also owns peers awaiting handshakes."""
        with self._state_lock:
            if self._closed:
                raise RuntimeError('node is closed')
            if self._started:
                return
            try:
                self.server.start()
            except (OSError, RuntimeError):
                self.close()
                raise
            self._started = True
        for address in self.peers:
            with self._state_lock:
                if self._closed:
                    return
                client = Client(*address, node_id=self.node_id, timeout=self.client_timeout,
                                on_activity=self._reporter.activity if self._reporter else None)
                self._pending_clients.add(client)
            registered = False
            try:
                if address == self.server.address:
                    raise ValueError('self connection')
                ack = client.connect()
                peer_id = identity(ack.node_id)
                with self._state_lock:
                    if self._closed:
                        return
                    if peer_id == self.node_id or peer_id in self.clients:
                        raise ValueError('self or duplicate peer identity')
                    self.clients[peer_id] = client
                    registered = True
                    self._pending_clients.remove(client)
                    if self._reporter is not None:
                        self._reporter.changed()
            except (OSError, ValueError) as error:
                with self._state_lock:
                    if self._closed:
                        return
                    self.peer_errors[address] = error
                logger.warning('peer %s:%s unavailable: %s', *address, error)
            finally:
                with self._state_lock:
                    self._pending_clients.discard(client)
                if not registered:
                    # connect() may have begun after close() first cancelled it.
                    client.close()
        with self._state_lock:
            if not self._closed and self._reporter is not None:
                self._reporter.start()
            if not self._closed and all(hasattr(client, 'ping') for client in self.clients.values()):
                self._peer_monitor = threading.Thread(target=self._monitor_peers, daemon=True)
                self._peer_monitor.start()

    def connected_peer_ids(self):
        """Snapshot only handshaken, currently usable outbound peer labels."""
        with self._state_lock:
            return sorted(self.clients)

    def _drop_peer(self, peer_id, client):
        with self._state_lock:
            if self.clients.get(peer_id) is client:
                self.clients.pop(peer_id)
                client.close()
                if self._reporter is not None:
                    self._reporter.changed()

    def _send_to_peer(self, peer_id, method, *args):
        with self._state_lock:
            client = self.clients.get(peer_id)
        if self._closed or client is None:
            raise ConnectionError(f'peer {peer_id!r} is not connected')
        try:
            return getattr(client, method)(*args)
        except (OSError, ProtocolError):
            self._drop_peer(peer_id, client)
            raise

    def send_code(self, peer_id, source):
        """Submit source once; remove a failed connection from observer edges."""
        return self._send_to_peer(peer_id, 'send_code', source)

    def send_infection(self, peer_id):
        """Explicitly send a benign infection-state notification."""
        return self._send_to_peer(peer_id, 'send_infection')

    def reconnect_peer(self, address):
        """Explicitly reconnect only a configured loopback endpoint after failure."""
        address = endpoint(*address)
        if address not in self.peers:
            raise ValueError('peer endpoint is not configured')
        with self._state_lock:
            if self._closed or not self._started:
                raise RuntimeError('node is not running')
            client = Client(*address, node_id=self.node_id, timeout=self.client_timeout,
                            on_activity=self._reporter.activity if self._reporter else None)
            self._pending_clients.add(client)
        registered = False
        try:
            ack = client.connect()
            peer_id = identity(ack.node_id)
            with self._state_lock:
                if self._closed or peer_id == self.node_id or peer_id in self.clients:
                    raise ValueError('closed, self, or duplicate peer')
                self.clients[peer_id] = client
                self.peer_errors.pop(address, None)
                registered = True
                if self._reporter is not None:
                    self._reporter.changed()
                return peer_id
        except (OSError, ValueError) as error:
            with self._state_lock:
                self.peer_errors[address] = error
            raise
        finally:
            with self._state_lock:
                self._pending_clients.discard(client)
            if not registered:
                client.close()

    def _monitor_peers(self):
        """Use explicit no-op pings to expire idle outbound peer connections."""
        while not self._peer_monitor_stop.wait(self._peer_interval):
            with self._state_lock:
                peers = tuple(self.clients.items())
            for peer_id, client in peers:
                if self._peer_monitor_stop.is_set():
                    break
                try:
                    client.ping()
                except (OSError, ProtocolError):
                    self._drop_peer(peer_id, client)

    def _infect(self, peer_id):
        if self.health == 'healthy':
            self.health = 'infected'
            if self._reporter is not None:
                self._reporter.changed()

    def request_stop(self):
        """Ask the owning application to leave its run and close this node."""
        self.stop_requested.set()
        self._peer_monitor_stop.set()

    def close(self):
        """Idempotently close connected and pending peers, then listener workers."""
        with self._state_lock:
            if self._closed:
                return
            self._closed = True
            self._peer_monitor_stop.set()
            clients = tuple(self.clients.values()) + tuple(self._pending_clients)
            self.clients.clear()
            self._pending_clients.clear()
        try:
            if self._reporter is not None:
                self._reporter.close()
            for client in clients:
                client.close()
        finally:
            self.server.close()
            if self._peer_monitor is not None and self._peer_monitor is not threading.current_thread():
                self._peer_monitor.join(timeout=2)


def _port(value):
    try:
        port = int(value)
        endpoint('127.0.0.1', port)
        return port
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def _peer(value):
    try:
        host, port = value.rsplit(':', 1)
        return endpoint(host.strip('[]'), _port(port))
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def _identity(value):
    try:
        return identity(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def parse_args(argv=None):
    """Parse CLI configuration without opening sockets or submitting work."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--node-id', required=True, type=_identity)
    parser.add_argument('--listen-port', type=_port, default=6000)
    parser.add_argument('--peer', action='append', type=_peer, default=[], metavar='IP:PORT')
    parser.add_argument('--allow-node-id', action='append', type=_identity, default=[])
    parser.add_argument('--demo', choices=tuple(EXAMPLES))
    parser.add_argument('--observer', type=_peer, metavar='IP:PORT')
    args = parser.parse_args(argv)
    if len(set(args.peer)) != len(args.peer):
        parser.error('duplicate peer endpoint')
    if ('127.0.0.1', args.listen_port) in args.peer:
        parser.error('self connection')
    return args


@contextmanager
def shutdown_signals():
    """Install cleanup signals before startup and restore them after cleanup."""
    stop = threading.Event()
    previous = {}
    try:
        for signum in (signal.SIGINT, signal.SIGTERM):
            previous[signum] = signal.signal(signum, lambda *_: stop.set())
        yield stop
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def wait_for_shutdown(stop, node=None):
    """Wait for the signal event managed by the CLI."""
    while not stop.wait(.2):
        if node is not None and node.stop_requested.is_set():
            return


def main(argv=None):
    """Run a node and optionally submit one selected source per connected peer."""
    args = parse_args(argv)
    instance = Node(args.node_id, peers=args.peer, port=args.listen_port, allowed_node_ids=args.allow_node_id, observer=args.observer)
    with shutdown_signals() as stop:
        try:
            instance.start()
            if args.demo is not None:
                for peer_id in instance.clients:
                    if stop.is_set():
                        break
                    try:
                        response = instance.send_code(peer_id, EXAMPLES[args.demo])
                        print(f'{peer_id}: {response.status}', flush=True)
                    except (OSError, ProtocolError) as error:
                        print(f'{peer_id}: transport failure: {error}', flush=True)
            wait_for_shutdown(stop, instance)
            return 0
        except KeyboardInterrupt:
            return 0
        except OSError as error:
            logger.error('node startup failed: %s', error)
            return 1
        finally:
            instance.close()


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(main())
