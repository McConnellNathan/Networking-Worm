"""Loopback observer, persistent experiment history, and live graph API."""
import argparse
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
from pathlib import Path
import socket
import sqlite3
import threading
import time
from urllib.parse import urlparse
import uuid

from protocol.validation import endpoint, identity

logger = logging.getLogger(__name__)
MAX_REPORT_BYTES = 64 * 1024


def _json(value):
    return json.dumps(value, separators=(',', ':'), sort_keys=True)


class ExperimentStore:
    """SQLite event log; all methods serialize access to one connection."""

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        with self._lock, self._db:
            self._db.execute('PRAGMA foreign_keys=ON')
            self._db.execute('CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, started REAL NOT NULL, ended REAL, initial TEXT NOT NULL)')
            self._db.execute('CREATE TABLE IF NOT EXISTS participants (run_id TEXT NOT NULL, node_id TEXT NOT NULL, instance_id TEXT NOT NULL, termination TEXT NOT NULL DEFAULT "pending", PRIMARY KEY(run_id,instance_id), FOREIGN KEY(run_id) REFERENCES runs(id))')
            self._db.execute('CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, at REAL NOT NULL, kind TEXT NOT NULL, node_id TEXT, data TEXT NOT NULL, FOREIGN KEY(run_id) REFERENCES runs(id))')
            # A previous observer process cannot still own this run. Preserve its
            # timeline and make its participant shutdown status inspectable.
            self._db.execute('UPDATE runs SET ended=? WHERE ended IS NULL', (time.time(),))

    def active(self):
        with self._lock:
            row = self._db.execute('SELECT id FROM runs WHERE ended IS NULL').fetchone()
            return row[0] if row else None

    def start(self, initial, participants):
        with self._lock, self._db:
            if self.active() is not None:
                raise RuntimeError('an experiment is already active')
            run_id = uuid.uuid4().hex
            self._db.execute('INSERT INTO runs VALUES (?,?,NULL,?)', (run_id, time.time(), _json(initial)))
            for node_id, instance_id in participants:
                self._db.execute('INSERT INTO participants(run_id,node_id,instance_id) VALUES (?,?,?)', (run_id, node_id, instance_id))
            return run_id

    def add_participant(self, run_id, node_id, instance_id):
        with self._lock, self._db:
            self._db.execute('INSERT OR IGNORE INTO participants(run_id,node_id,instance_id) VALUES (?,?,?)', (run_id, node_id, instance_id))

    def participant_run(self, instance_id):
        with self._lock:
            row = self._db.execute('SELECT run_id FROM participants WHERE instance_id=? AND run_id IN (SELECT id FROM runs WHERE ended IS NOT NULL) ORDER BY rowid DESC LIMIT 1', (instance_id,)).fetchone()
            return row[0] if row else None

    def participants(self, run_id):
        with self._lock:
            rows = self._db.execute('SELECT node_id,instance_id,termination FROM participants WHERE run_id=? ORDER BY node_id', (run_id,)).fetchall()
            return [dict(zip(('node_id', 'instance_id', 'termination'), row)) for row in rows]

    def termination(self, run_id, instance_id, status):
        if status not in ('pending', 'acknowledged', 'unreachable', 'unconfirmed'):
            raise ValueError('invalid termination status')
        with self._lock, self._db:
            self._db.execute('UPDATE participants SET termination=? WHERE run_id=? AND instance_id=?', (status, run_id, instance_id))

    def record(self, run_id, kind, node_id, data, *, at=None):
        with self._lock, self._db:
            self._db.execute('INSERT INTO events(run_id,at,kind,node_id,data) VALUES (?,?,?,?,?)', (run_id, time.time() if at is None else at, kind, node_id, _json(data)))

    def end(self, run_id, *, at=None):
        ended = time.time() if at is None else at
        with self._lock, self._db:
            cursor = self._db.execute('UPDATE runs SET ended=? WHERE id=? AND ended IS NULL', (ended, run_id))
            if cursor.rowcount != 1:
                raise ValueError('run is missing or already ended')

    def runs(self):
        with self._lock:
            rows = self._db.execute('SELECT id,started,ended FROM runs ORDER BY started DESC').fetchall()
            return [dict(zip(('id', 'started', 'ended'), row)) for row in rows]

    def timeline(self, run_id):
        with self._lock:
            row = self._db.execute('SELECT started,ended,initial FROM runs WHERE id=?', (run_id,)).fetchone()
            if row is None:
                raise KeyError(run_id)
            rows = self._db.execute('SELECT id,at,kind,node_id,data FROM events WHERE run_id=? ORDER BY id', (run_id,)).fetchall()
            events = [{'id': eid, 'at': at, 'kind': kind, 'node_id': node_id, 'data': json.loads(data)} for eid, at, kind, node_id, data in rows]
            return {'id': run_id, 'started': row[0], 'ended': row[1], 'initial': json.loads(row[2]), 'events': events, 'participants': self.participants(run_id)}

    def frame(self, run_id, *, before_event=None, at=None):
        """Reconstruct the graph through an event count or absolute timestamp."""
        timeline = self.timeline(run_id)
        nodes = deepcopy(timeline['initial'])
        for index, event in enumerate(timeline['events']):
            if before_event is not None and index >= before_event:
                break
            if at is not None and event['at'] > at:
                break
            node_id = event['node_id']
            if event['kind'] in ('state', 'online'):
                nodes[node_id] = deepcopy(event['data'])
            elif event['kind'] == 'offline' and node_id in nodes:
                nodes[node_id]['online'] = False
        return nodes

    def close(self):
        with self._lock:
            self._db.close()


class _NodeConnection:
    def __init__(self, sock):
        self.sock = sock
        self.lock = threading.Lock()
        self.node_id = None
        self.instance_id = None

    def send(self, message):
        with self.lock:
            self.sock.sendall((_json(message) + '\n').encode('utf-8'))

    def close(self):
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()


def _report_state(message):
    node_id = identity(message.get('node_id'))
    instance_id = identity(message.get('instance_id'))
    health = message.get('health')
    peers = message.get('peers')
    if health not in ('healthy', 'infected') or not isinstance(peers, list) or len(peers) > 1024:
        raise ValueError('invalid state report')
    peer_ids = [identity(item) for item in peers]
    if len(set(peer_ids)) != len(peer_ids) or node_id in peer_ids:
        raise ValueError('duplicate or self peer')
    return node_id, instance_id, {'health': health, 'peers': sorted(peer_ids), 'online': True, 'last_seen': time.time()}


class ObserverService:
    """Accept node reports, control one run, and expose a local HTTP graph API."""

    def __init__(self, *, db_path='experiments.sqlite', host='127.0.0.1', port=7000,
                 http_port=7001, heartbeat_timeout=15, max_nodes=256):
        self.address = endpoint(host, port, allow_zero=True)
        self.http_address = endpoint(host, http_port, allow_zero=True)
        if heartbeat_timeout <= 0 or max_nodes < 1:
            raise ValueError('heartbeat timeout and capacity must be positive')
        self.heartbeat_timeout = heartbeat_timeout
        self.max_nodes = max_nodes
        self.store = ExperimentStore(db_path)
        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        self._nodes = {}
        self._connections = {}
        self._all_connections = set()
        self._handlers = set()
        self._stop = threading.Event()
        self._listener = None
        self._http = None
        self._accept_thread = None
        self._monitor_thread = None
        self._http_thread = None
        self._active_run = None

    def start(self):
        if self._stop.is_set():
            raise RuntimeError('observer is closed')
        if self._listener is not None:
            return
        family = socket.AF_INET6 if ':' in self.address[0] else socket.AF_INET
        listener = socket.socket(family, socket.SOCK_STREAM)
        try:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(self.address)
            listener.listen(self.max_nodes)
            listener.settimeout(.2)
            http = ThreadingHTTPServer(self.http_address, self._http_handler())
            http.daemon_threads = True
        except Exception:
            listener.close()
            raise
        self._listener = listener
        self._http = http
        self.address = listener.getsockname()[:2]
        self.http_address = http.server_address[:2]
        self._accept_thread = threading.Thread(target=self._accept, daemon=True)
        self._monitor_thread = threading.Thread(target=self._monitor, daemon=True)
        self._http_thread = threading.Thread(target=http.serve_forever, daemon=True)
        for thread in (self._accept_thread, self._monitor_thread, self._http_thread):
            thread.start()

    def _accept(self):
        while not self._stop.is_set():
            try:
                sock, _ = self._listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with self._lock:
                if len(self._all_connections) >= self.max_nodes:
                    sock.close()
                    continue
                connection = _NodeConnection(sock)
                self._all_connections.add(connection)
                thread = threading.Thread(target=self._serve_node, args=(connection,), daemon=True)
                self._handlers.add(thread)
                thread.start()

    def _serve_node(self, connection):
        sock = connection.sock
        sock.settimeout(.3)
        data = bytearray()
        try:
            while not self._stop.is_set():
                try:
                    chunk = sock.recv(4096)
                except socket.timeout:
                    continue
                if not chunk:
                    break
                data.extend(chunk)
                if len(data) > MAX_REPORT_BYTES:
                    raise ValueError('report frame too large')
                while b'\n' in data:
                    line, _, rest = data.partition(b'\n')
                    data = bytearray(rest)
                    message = json.loads(line.decode('utf-8'))
                    if not isinstance(message, dict):
                        raise ValueError('report must be an object')
                    self._process_report(connection, message)
        except (OSError, ValueError, UnicodeError):
            logger.debug('observer node connection closed', exc_info=True)
        finally:
            connection.close()
            with self._lock:
                self._all_connections.discard(connection)
                self._handlers.discard(threading.current_thread())
                if connection.node_id is not None and self._connections.get(connection.node_id) is connection:
                    self._connections.pop(connection.node_id, None)
                    self._mark_offline(connection.node_id)

    def _process_report(self, connection, message):
        kind = message.get('type')
        if kind == 'register':
            if connection.node_id is not None:
                raise ValueError('duplicate registration')
            node_id, instance_id, state = _report_state(message)
            with self._lock:
                old = self._connections.get(node_id)
                if old is not None:
                    old.close()
                connection.node_id, connection.instance_id = node_id, instance_id
                self._connections[node_id] = connection
                self._update_state(node_id, instance_id, state)
                ended_run = self.store.participant_run(instance_id)
            if ended_run is not None:
                connection.send({'type': 'terminate', 'run_id': ended_run})
            return
        if connection.node_id is None:
            raise ValueError('register before reporting')
        if kind == 'state':
            node_id, instance_id, state = _report_state(message)
            if (node_id, instance_id) != (connection.node_id, connection.instance_id):
                raise ValueError('state identity mismatch')
            with self._lock:
                self._update_state(node_id, instance_id, state)
        elif kind == 'heartbeat':
            with self._lock:
                state = self._nodes[connection.node_id]
                was_offline = not state['online']
                state['last_seen'] = time.time()
                state['online'] = True
                if was_offline:
                    self._record_if_participant('online', connection.node_id, state)
        elif kind == 'terminate_ack':
            run_id = message.get('run_id')
            with self._condition:
                if any(p['instance_id'] == connection.instance_id for p in self.store.participants(run_id)):
                    self.store.termination(run_id, connection.instance_id, 'acknowledged')
                    self._condition.notify_all()
        else:
            raise ValueError('unknown report')

    def _record_if_participant(self, kind, node_id, state):
        if self._active_run is None:
            return
        instance_id = self._nodes[node_id]['instance_id']
        if any(p['instance_id'] == instance_id for p in self.store.participants(self._active_run)):
            payload = {key: value for key, value in state.items() if key != 'instance_id'}
            self.store.record(self._active_run, kind, node_id, payload)

    def _update_state(self, node_id, instance_id, state):
        prior = self._nodes.get(node_id)
        state['instance_id'] = instance_id
        self._nodes[node_id] = state
        if prior is None or any(prior.get(key) != state.get(key) for key in ('health', 'peers', 'online', 'instance_id')):
            self._record_if_participant('state', node_id, state)

    def _mark_offline(self, node_id):
        state = self._nodes.get(node_id)
        if state and state['online']:
            state['online'] = False
            self._record_if_participant('offline', node_id, state)

    def _monitor(self):
        while not self._stop.wait(.25):
            with self._lock:
                for node_id, state in list(self._nodes.items()):
                    if state['online'] and time.time() - state['last_seen'] > self.heartbeat_timeout:
                        self._mark_offline(node_id)
                        connection = self._connections.get(node_id)
                        if connection is not None:
                            connection.close()

    def live_state(self):
        with self._lock:
            nodes = {node_id: {key: value for key, value in state.items() if key != 'instance_id'} for node_id, state in self._nodes.items()}
            return {'nodes': deepcopy(nodes), 'active_run': self._active_run}

    def start_run(self):
        with self._lock:
            if self._active_run is not None:
                raise RuntimeError('an experiment is already active')
            participants = [(node_id, state['instance_id']) for node_id, state in self._nodes.items() if state['online']]
            initial = {node_id: {key: value for key, value in self._nodes[node_id].items() if key != 'instance_id'} for node_id, _ in participants}
            self._active_run = self.store.start(initial, participants)
            return self._active_run

    def end_run(self, run_id, *, timeout=2):
        with self._condition:
            if run_id != self._active_run:
                raise ValueError('run is not active')
            participants = self.store.participants(run_id)
            self.store.end(run_id)
            self._active_run = None
            for participant in participants:
                connection = self._connections.get(participant['node_id'])
                if connection is None or connection.instance_id != participant['instance_id']:
                    self.store.termination(run_id, participant['instance_id'], 'unreachable')
                    continue
                try:
                    connection.send({'type': 'terminate', 'run_id': run_id})
                except OSError:
                    self.store.termination(run_id, participant['instance_id'], 'unreachable')
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if all(p['termination'] != 'pending' for p in self.store.participants(run_id)):
                    break
                self._condition.wait(timeout=deadline - time.monotonic())
            for participant in self.store.participants(run_id):
                if participant['termination'] == 'pending':
                    self.store.termination(run_id, participant['instance_id'], 'unconfirmed')
            return {'id': run_id, 'participants': {p['node_id']: p['termination'] for p in self.store.participants(run_id)}}

    def _http_handler(self):
        service = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def respond(self, status, value):
                body = _json(value).encode('utf-8')
                self.send_response(status)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                path = urlparse(self.path).path
                if path == '/':
                    body = Path(__file__).with_name('observer_ui.html').read_bytes()
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/html; charset=utf-8')
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif path == '/api/state':
                    self.respond(200, service.live_state())
                elif path == '/api/experiments':
                    self.respond(200, service.store.runs())
                elif path.startswith('/api/experiments/'):
                    try:
                        self.respond(200, service.store.timeline(path.split('/')[-1]))
                    except KeyError:
                        self.respond(404, {'error': 'run not found'})
                else:
                    self.respond(404, {'error': 'not found'})

            def do_POST(self):
                path = urlparse(self.path).path
                try:
                    if path == '/api/experiments':
                        self.respond(201, {'id': service.start_run()})
                    elif path.startswith('/api/experiments/') and path.endswith('/end'):
                        self.respond(200, service.end_run(path.split('/')[-2]))
                    else:
                        self.respond(404, {'error': 'not found'})
                except (RuntimeError, ValueError) as error:
                    self.respond(409, {'error': str(error)})

        return Handler

    def close(self):
        if self._stop.is_set():
            return
        self._stop.set()
        if self._listener is not None:
            self._listener.close()
        if self._http is not None:
            self._http.shutdown()
            self._http.server_close()
        with self._lock:
            connections = tuple(self._all_connections)
            handlers = tuple(self._handlers)
        for connection in connections:
            connection.close()
        for thread in (*handlers, self._accept_thread, self._monitor_thread, self._http_thread):
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout=2)
        self.store.close()
