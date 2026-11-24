"""Messaging node for loopback or topology addresses. Startup connects peers."""

import argparse
import logging
import signal
import threading
from contextlib import contextmanager

import infections

from protocol.background import (
    DEFAULT_MAX_INTERVAL,
    DEFAULT_MIN_INTERVAL,
    BackgroundSender,
    check_intervals,
)
from protocol.client import Client
from protocol.examples import run_demo
from protocol.executor import positive_timeout
from protocol.framing import ProtocolError
from protocol.observer_client import ObserverReporter
from protocol.server import Server
from protocol.validation import allow_addresses, endpoint, identity

logger = logging.getLogger(__name__)


class Node:
    """Own one listener and one client per configured peer; expose peer failures."""

    def __init__(
        self,
        node_id,
        peers=(),
        *,
        host="127.0.0.1",
        port=6000,
        allowed_node_ids=(),
        client_timeout=10,
        observer=None,
        trusted_context=None,
        infection=None,
        initially_infected=False,
        background_interval=(DEFAULT_MIN_INTERVAL, DEFAULT_MAX_INTERVAL),
        background_rng=None,
        scan_candidates=(),
        services=(),
        infection_service=None,
        **server_options,
    ):
        self.node_id = identity(node_id)
        # None disables background messages; otherwise (min, max) seconds.
        self._background_stop = threading.Event()
        self._background = (
            None
            if background_interval is None
            else BackgroundSender(
                self,
                *background_interval,
                rng=background_rng,
                wait=self._background_stop.wait,
            )
        )
        self._background_thread = None
        self.infection = infection
        self.initially_infected = bool(initially_infected)
        local = endpoint(host, port, allow_zero=True)
        self.peers = tuple(endpoint(*peer) for peer in peers)
        if len(set(self.peers)) != len(self.peers):
            raise ValueError("duplicate peer endpoint")
        if local in self.peers:
            raise ValueError("self connection")
        # Endpoints a discovery infection is permitted to probe and infect. Each
        # is validated like a peer, so it can only be loopback or an allowlisted
        # private topology address -- discovery can never wander off the segment.
        self.scan_candidates = tuple(endpoint(*c) for c in scan_candidates)
        # Services this node runs, and the service this node's outbound
        # infections target. A peer-driven infection lands only when its target
        # service is one this node runs; infection_service=None targets anything.
        self.services = frozenset(services)
        self.infection_service = infection_service
        admitted = frozenset(identity(value) for value in allowed_node_ids)
        self.client_timeout = positive_timeout(client_timeout)
        self.trusted_context = trusted_context
        if trusted_context is not None:
            if trusted_context.node_id != self.node_id:
                raise ValueError("trusted context node mismatch")
            for address in self.peers:
                trusted_context.expected_peer(address)
            for address in self.scan_candidates:
                trusted_context.expected_peer(address)
        self.health = "healthy"
        self.infected_by = None  # The linked node that infected this one, if any.
        self.stop_requested = threading.Event()
        self._reporter = (
            ObserverReporter(self, observer) if observer is not None else None
        )
        self.server = Server(
            self.node_id,
            host=local[0],
            port=local[1],
            allowed_node_ids=admitted,
            on_infection=self._infect,
            on_activity=self._reporter.activity if self._reporter else None,
            trusted_context=trusted_context,
            **server_options,
        )
        self.clients = {}
        self._peer_addresses = {}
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
                raise RuntimeError("node is closed")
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
                client = Client(
                    *address,
                    node_id=self.node_id,
                    timeout=self.client_timeout,
                    on_activity=self._reporter.activity if self._reporter else None,
                    trusted_context=self.trusted_context,
                )
                self._pending_clients.add(client)
            registered = False
            try:
                if address == self.server.address:
                    raise ValueError("self connection")
                ack = client.connect()
                peer_id = identity(ack.node_id)
                with self._state_lock:
                    if self._closed:
                        return
                    if peer_id == self.node_id or peer_id in self.clients:
                        raise ValueError("self or duplicate peer identity")
                    self.clients[peer_id] = client
                    self._peer_addresses[peer_id] = address
                    registered = True
                    self._pending_clients.remove(client)
                    if self._reporter is not None:
                        self._reporter.changed()
            except (OSError, ValueError) as error:
                with self._state_lock:
                    if self._closed:
                        return
                    self.peer_errors[address] = error
                logger.warning("peer %s:%s unavailable: %s", *address, error)
            finally:
                with self._state_lock:
                    self._pending_clients.discard(client)
                if not registered:
                    # connect() may have begun after close() first cancelled it.
                    client.close()
        with self._state_lock:
            if not self._closed and self._reporter is not None:
                self._reporter.start()
            if not self._closed and all(
                hasattr(client, "ping") for client in self.clients.values()
            ):
                self._peer_monitor = threading.Thread(
                    target=self._monitor_peers, daemon=True
                )
                self._peer_monitor.start()

    def connected_peer_ids(self):
        """Snapshot only handshaken, currently usable outbound peer labels."""
        with self._state_lock:
            return sorted(self.clients)

    def _drop_peer(self, peer_id, client):
        with self._state_lock:
            if self.clients.get(peer_id) is client:
                self.clients.pop(peer_id)
                self._peer_addresses.pop(peer_id, None)
                client.close()
                if self._reporter is not None:
                    self._reporter.changed()

    def _send_to_peer(self, peer_id, method, *args):
        with self._state_lock:
            client = self.clients.get(peer_id)
        if self._closed or client is None:
            raise ConnectionError(f"peer {peer_id!r} is not connected")
        try:
            return getattr(client, method)(*args)
        except (OSError, ProtocolError):
            self._drop_peer(peer_id, client)
            raise

    def send_artifact(self, peer_id, path, kind):
        """Transfer a prebuilt approved file without launching it on the peer."""
        return self._send_to_peer(peer_id, "send_artifact", path, kind)

    def execute_artifact(self, peer_id, digest):
        """Explicitly execute this peer connection's verified staged digest once."""
        return self._send_to_peer(peer_id, "execute_artifact", digest)

    def send_background(self, peer_id, text):
        """Send one benign background message to a connected linked peer."""
        return self._send_to_peer(peer_id, "send_background", text)

    def send_infection(self, peer_id):
        """Explicitly send a benign infection-state notification.

        The notice carries this node's configured target service, so a peer that
        does not run that service stays healthy.
        """
        return self._send_to_peer(peer_id, "send_infection", self.infection_service)

    def infect_endpoint(self, host, port):
        """Dial a discovered endpoint, send one infection, then close.

        Used only by discovery infections, which find reachable nodes by their
        address instead of by a declared link. The endpoint must be loopback or
        an allowlisted private topology address, and the peer admits this node's
        id only if the topology opted into segment-wide discovery. The node --
        never the infection -- does the networking, and all that crosses the
        wire is the benign infection notice. Returns the infected peer's id, or
        None if the endpoint was this node itself or another unreachable id.
        """
        address = endpoint(host, port)
        with self._state_lock:
            if self._closed or not self._started:
                raise RuntimeError("node is not running")
            if address == self.server.address:
                return None
            client = Client(
                *address,
                node_id=self.node_id,
                timeout=self.client_timeout,
                on_activity=self._reporter.activity if self._reporter else None,
                trusted_context=self.trusted_context,
            )
            self._pending_clients.add(client)
        try:
            ack = client.connect()
            peer_id = identity(ack.node_id)
            if peer_id == self.node_id:
                return None
            client.send_infection(self.infection_service)
            return peer_id
        finally:
            with self._state_lock:
                self._pending_clients.discard(client)
            client.close()

    def reconnect_peer(self, address):
        """Reconnect only a configured peer endpoint after failure."""
        address = endpoint(*address)
        if address not in self.peers:
            raise ValueError("peer endpoint is not configured")
        with self._state_lock:
            if self._closed or not self._started:
                raise RuntimeError("node is not running")
            client = Client(
                *address,
                node_id=self.node_id,
                timeout=self.client_timeout,
                on_activity=self._reporter.activity if self._reporter else None,
                trusted_context=self.trusted_context,
            )
            self._pending_clients.add(client)
        registered = False
        try:
            ack = client.connect()
            peer_id = identity(ack.node_id)
            with self._state_lock:
                if self._closed or peer_id == self.node_id or peer_id in self.clients:
                    raise ValueError("closed, self, or duplicate peer")
                self.clients[peer_id] = client
                self._peer_addresses[peer_id] = address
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
        """Ping connected peers and redial configured peers that are not connected.

        A peer that started later than this node is only reachable by redialling.
        Only endpoints from the node's own configuration are ever dialled.
        """
        while not self._peer_monitor_stop.wait(self._peer_interval):
            with self._state_lock:
                peers = tuple(self.clients.items())
                connected = set(self._peer_addresses.values())
            for address in self.peers:
                if self._peer_monitor_stop.is_set():
                    break
                if address not in connected:
                    try:
                        self.reconnect_peer(address)
                    except (OSError, ValueError, RuntimeError) as error:
                        logger.debug("peer %s:%s still unavailable: %s", *address, error)
            for peer_id, client in peers:
                if self._peer_monitor_stop.is_set():
                    break
                try:
                    client.ping()
                except (OSError, ProtocolError):
                    self._drop_peer(peer_id, client)

    def _infect(self, peer_id, service=None):
        """Flip to infected once, report it, then let the infection act.

        Returns whether this node is (now or already) infected. A peer-driven
        attempt whose ``service`` this node does not run is rejected: the node
        stays healthy and the caller learns the host was not vulnerable. A seed
        infection (``service`` None) is never rejected. The return value lets the
        server record a reachable-but-immune attempt as a failed infection.
        """
        with self._state_lock:
            if self.health != "healthy":
                return True  # already compromised; the attempt did not fail
            if service is not None and service not in self.services:
                immune = True
            else:
                immune = False
                # infected_by first: the reporter reads health, then infected_by.
                self.infected_by = peer_id
                self.health = "infected"
        if immune:
            return False
        if self._reporter is not None:
            self._reporter.changed()
        if self.infection is not None:
            # A worker thread: the peer that infected us must get its reply now.
            threading.Thread(target=self._run_infection, daemon=True).start()
        return True

    def _run_infection(self):
        # Act only once the observer has saved this infection, so a replay
        # never shows a neighbour infected by a node still recorded healthy.
        if self._reporter is not None and not self._reporter.wait_infection_recorded():
            logger.info("node %s stopped before its infection was recorded", self.node_id)
            return
        try:
            self.infection.on_infected(self)
        except Exception:  # noqa: BLE001 - infection code is swappable and untrusted
            logger.exception("infection failed on node %s", self.node_id)

    def on_run_started(self):
        """Called when the observer says the experiment is active."""
        with self._state_lock:
            if (
                self._background is not None
                and self._background_thread is None
                and not self._closed
            ):
                self._background_thread = threading.Thread(
                    target=self._background.run, daemon=True
                )
                self._background_thread.start()
        if self.initially_infected:
            self._infect(None)

    def request_stop(self):
        """Ask the owning application to leave its run and close this node."""
        self.stop_requested.set()
        self._peer_monitor_stop.set()
        self._background_stop.set()

    def close(self):
        """Idempotently close connected and pending peers, then listener workers."""
        with self._state_lock:
            if self._closed:
                return
            self._closed = True
            self._peer_monitor_stop.set()
            self._background_stop.set()
            clients = tuple(self.clients.values()) + tuple(self._pending_clients)
            self.clients.clear()
            self._peer_addresses.clear()
            self._pending_clients.clear()
        try:
            if self._reporter is not None:
                self._reporter.close()
            for client in clients:
                client.close()
        finally:
            self.server.close()
            if (
                self._peer_monitor is not None
                and self._peer_monitor is not threading.current_thread()
            ):
                self._peer_monitor.join(timeout=2)
            if (
                self._background_thread is not None
                and self._background_thread is not threading.current_thread()
            ):
                self._background_thread.join(timeout=2)


def _port(value):
    try:
        port = int(value)
        endpoint("127.0.0.1", port)
        return port
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def _peer(value):
    """Split IP:PORT. The host is checked after the whole command line is read."""
    try:
        host, port = value.rsplit(":", 1)
        return host.strip("[]"), _port(port)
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
    parser.add_argument("--node-id", required=True, type=_identity)
    parser.add_argument("--host", default="127.0.0.1", metavar="IP")
    parser.add_argument("--listen-port", type=_port, default=6000)
    parser.add_argument(
        "--peer", action="append", type=_peer, default=[], metavar="IP:PORT"
    )
    parser.add_argument("--allow-node-id", action="append", type=_identity, default=[])
    parser.add_argument(
        "--demo",
        metavar="PREBUILT_ARTIFACT",
        help="approved prebuilt artifact; requires controller injection",
    )
    parser.add_argument(
        "--artifact-kind", choices=("python-pyc", "linux-elf"), default="python-pyc"
    )
    parser.add_argument("--observer", type=_peer, metavar="IP:PORT")
    parser.add_argument(
        "--infection",
        choices=infections.NAMES,
        default="none",
        help="what this node does when it becomes infected",
    )
    parser.add_argument(
        "--initially-infected",
        action="store_true",
        help="become infected when the experiment starts",
    )
    parser.add_argument(
        "--scan-candidate",
        action="append",
        type=_peer,
        default=[],
        metavar="IP:PORT",
        help="an endpoint a discovery infection may probe and infect (repeatable)",
    )
    parser.add_argument(
        "--service",
        action="append",
        default=[],
        metavar="NAME",
        help="a service this node runs; a targeted infection lands only on a match (repeatable)",
    )
    parser.add_argument(
        "--infection-service",
        metavar="NAME",
        help="the service this node's infections target; omit to infect any node",
    )
    background = parser.add_mutually_exclusive_group()
    background.add_argument(
        "--background-interval",
        nargs=2,
        type=float,
        metavar=("MIN", "MAX"),
        default=(DEFAULT_MIN_INTERVAL, DEFAULT_MAX_INTERVAL),
        help="seconds between background messages to linked nodes",
    )
    background.add_argument(
        "--no-background-messages",
        dest="background_interval",
        action="store_const",
        const=None,
        help="send no background messages",
    )
    args = parser.parse_args(argv)
    if args.background_interval is not None:
        try:
            args.background_interval = check_intervals(*args.background_interval)
        except ValueError as error:
            parser.error(str(error))
    # The addresses named on the command line are the only non-loopback
    # addresses this process may use. They are allowed once, then validated.
    try:
        allow_addresses(
            [args.host]
            + [host for host, _ in args.peer]
            + [host for host, _ in args.scan_candidate]
            + ([args.observer[0]] if args.observer else [])
        )
        args.host = endpoint(args.host, args.listen_port)[0]
        args.peer = [endpoint(*peer) for peer in args.peer]
        args.scan_candidate = [endpoint(*c) for c in args.scan_candidate]
        if args.observer:
            args.observer = endpoint(*args.observer)
    except ValueError as error:
        parser.error(str(error))
    if len(set(args.peer)) != len(args.peer):
        parser.error("duplicate peer endpoint")
    if (args.host, args.listen_port) in args.peer:
        parser.error("self connection")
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
    while not stop.wait(0.2):
        if node is not None and node.stop_requested.is_set():
            return


def main(argv=None, *, trusted_context=None):
    """Run a node; artifact demos require a context injected by the trusted controller."""
    args = parse_args(argv)
    if args.demo is not None and trusted_context is None:
        logger.error(
            "artifact demo requires independently provisioned controller context"
        )
        return 1
    instance = Node(
        args.node_id,
        peers=args.peer,
        host=args.host,
        port=args.listen_port,
        allowed_node_ids=args.allow_node_id,
        observer=args.observer,
        trusted_context=trusted_context,
        infection=infections.load(args.infection),
        initially_infected=args.initially_infected,
        background_interval=args.background_interval,
        scan_candidates=args.scan_candidate,
        services=args.service,
        infection_service=args.infection_service,
    )
    with shutdown_signals() as stop:
        try:
            instance.start()
            if args.demo is not None:
                for peer_id in instance.clients:
                    if stop.is_set():
                        break
                    try:
                        response = run_demo(
                            instance, peer_id, args.demo, args.artifact_kind
                        )
                        print(f"{peer_id}: {response.status}", flush=True)
                    except (OSError, ProtocolError) as error:
                        print(f"{peer_id}: transport failure: {error}", flush=True)
            wait_for_shutdown(stop, instance)
            return 0
        except KeyboardInterrupt:
            return 0
        except OSError as error:
            logger.error("node startup failed: %s", error)
            return 1
        finally:
            instance.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(main())
