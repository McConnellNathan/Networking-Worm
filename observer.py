"""Observer: node reports, experiment control, saved history, and replay API."""

import argparse
import ipaddress
import json
import logging
import os
import socket
import sqlite3
import threading
import time
import uuid
import webbrowser
from collections import deque
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from protocol.validation import allow_addresses, endpoint, identity

logger = logging.getLogger(__name__)
MAX_REPORT_BYTES = 64 * 1024


def _json(value):
    return json.dumps(value, separators=(",", ":"), sort_keys=True)


class ExperimentStore:
    """Thread-safe SQLite log; replay reads only the saved initial graph and events."""

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        with self._lock, self._db:
            self._db.execute("PRAGMA foreign_keys=ON")
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, started REAL NOT NULL, "
                'ended REAL, initial TEXT NOT NULL, status TEXT NOT NULL DEFAULT "active")'
            )
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS participants (run_id TEXT NOT NULL, node_id TEXT NOT NULL, "
                'instance_id TEXT NOT NULL, termination TEXT NOT NULL DEFAULT "pending", '
                "command_sent INTEGER NOT NULL DEFAULT 0, acknowledged INTEGER NOT NULL DEFAULT 0, "
                "connection_closed INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(run_id,instance_id), "
                "FOREIGN KEY(run_id) REFERENCES runs(id))"
            )
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "run_id TEXT NOT NULL, at REAL NOT NULL, kind TEXT NOT NULL, "
                "node_id TEXT, data TEXT NOT NULL, FOREIGN KEY(run_id) REFERENCES runs(id))"
            )
            # Upgrade databases created before the explicit run/shutdown statuses.
            run_columns = {
                row[1] for row in self._db.execute("PRAGMA table_info(runs)")
            }
            if "status" not in run_columns:
                self._db.execute(
                    'ALTER TABLE runs ADD COLUMN status TEXT NOT NULL DEFAULT "active"'
                )
                self._db.execute(
                    'UPDATE runs SET status="completed" WHERE ended IS NOT NULL'
                )
            participant_columns = {
                row[1] for row in self._db.execute("PRAGMA table_info(participants)")
            }
            for name in ("command_sent", "acknowledged", "connection_closed"):
                if name not in participant_columns:
                    self._db.execute(
                        f"ALTER TABLE participants ADD COLUMN {name} INTEGER NOT NULL DEFAULT 0"
                    )
            # A previous observer process cannot own a still-active run.
            self._db.execute(
                'UPDATE runs SET ended=?, status="interrupted" WHERE ended IS NULL',
                (time.time(),),
            )
            self._db.execute(
                "UPDATE participants SET termination='unreachable' WHERE command_sent=0 "
                "AND run_id IN (SELECT id FROM runs WHERE status='interrupted')"
            )

    def active(self):
        with self._lock:
            row = self._db.execute("SELECT id FROM runs WHERE ended IS NULL").fetchone()
            return row[0] if row else None

    def start(self, initial, participants, *, run_id=None):
        with self._lock, self._db:
            if self.active() is not None:
                raise RuntimeError("an experiment is already active")
            run_id = run_id or uuid.uuid4().hex
            self._db.execute(
                'INSERT INTO runs(id,started,ended,initial,status) VALUES (?,?,NULL,?,"active")',
                (run_id, time.time(), _json(initial)),
            )
            for node_id, instance_id in participants:
                self.add_participant(run_id, node_id, instance_id)
            return run_id

    def add_participant(self, run_id, node_id, instance_id):
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR IGNORE INTO participants(run_id,node_id,instance_id) VALUES (?,?,?)",
                (run_id, node_id, instance_id),
            )

    def participant_run(self, instance_id):
        with self._lock:
            row = self._db.execute(
                "SELECT run_id FROM participants WHERE instance_id=? "
                "AND run_id IN (SELECT id FROM runs WHERE ended IS NOT NULL) "
                "ORDER BY rowid DESC LIMIT 1",
                (instance_id,),
            ).fetchone()
            return row[0] if row else None

    def participants(self, run_id):
        with self._lock:
            rows = self._db.execute(
                "SELECT node_id,instance_id,termination FROM participants WHERE run_id=? ORDER BY node_id",
                (run_id,),
            ).fetchall()
            return [
                dict(zip(("node_id", "instance_id", "termination"), row))
                for row in rows
            ]

    def shutdown_states(self, run_id):
        """Separate command delivery, receipt, and connection loss; never infer process exit."""
        with self._lock:
            rows = self._db.execute(
                "SELECT node_id,instance_id,termination,command_sent,acknowledged,connection_closed "
                "FROM participants WHERE run_id=? ORDER BY node_id",
                (run_id,),
            ).fetchall()
            return [
                {
                    "node_id": node_id,
                    "instance_id": instance_id,
                    "status": status,
                    "command_sent": bool(sent),
                    "command_acknowledged": bool(ack),
                    "connection_closed": bool(closed),
                    "process_exit_confirmed": False,
                }
                for node_id, instance_id, status, sent, ack, closed in rows
            ]

    def termination(self, run_id, instance_id, status):
        allowed = (
            "pending",
            "sent",
            "acknowledged",
            "unreachable",
            "timed_out",
            "connection_closed",
            "unconfirmed",
        )
        if status not in allowed:
            raise ValueError("invalid termination status")
        with self._lock, self._db:
            self._db.execute(
                "UPDATE participants SET termination=?, "
                "command_sent=CASE WHEN ? IN ('sent','acknowledged','timed_out','connection_closed') THEN 1 ELSE command_sent END, "
                "acknowledged=CASE WHEN ?='acknowledged' THEN 1 ELSE acknowledged END, "
                "connection_closed=CASE WHEN ?='connection_closed' THEN 1 ELSE connection_closed END "
                "WHERE run_id=? AND instance_id=?",
                (status, status, status, status, run_id, instance_id),
            )

    def connection_closed(self, run_id, instance_id):
        with self._lock, self._db:
            self._db.execute(
                "UPDATE participants SET connection_closed=1 WHERE run_id=? AND instance_id=?",
                (run_id, instance_id),
            )

    def record(self, run_id, kind, node_id, data, *, at=None):
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO events(run_id,at,kind,node_id,data) VALUES (?,?,?,?,?)",
                (run_id, time.time() if at is None else at, kind, node_id, _json(data)),
            )

    def events_page(self, run_id, *, after=0, limit=200):
        """Return an ID-cursor page without loading the full saved timeline."""
        if after < 0:
            raise ValueError("invalid cursor")
        limit = max(1, min(int(limit), 1000))
        with self._lock:
            if not self._db.execute(
                "SELECT 1 FROM runs WHERE id=?", (run_id,)
            ).fetchone():
                raise KeyError(run_id)
            rows = self._db.execute(
                "SELECT id,at,kind,node_id,data FROM events WHERE run_id=? AND id>? ORDER BY id LIMIT ?",
                (run_id, after, limit + 1),
            ).fetchall()
        events = [
            {
                "id": eid,
                "at": at,
                "kind": kind,
                "node_id": node_id,
                "data": json.loads(data),
            }
            for eid, at, kind, node_id, data in rows[:limit]
        ]
        return {
            "events": events,
            "cursor": events[-1]["id"] if events else after,
            "has_more": len(rows) > limit,
        }

    def run_metadata(self, run_id):
        with self._lock:
            row = self._db.execute(
                "SELECT started,ended,initial,status FROM runs WHERE id=?", (run_id,)
            ).fetchone()
            if row is None:
                raise KeyError(run_id)
            count = self._db.execute(
                "SELECT count(*) FROM events WHERE run_id=?", (run_id,)
            ).fetchone()[0]
        return {
            "id": run_id,
            "started": row[0],
            "ended": row[1],
            "initial": json.loads(row[2]),
            "status": row[3],
            "event_count": count,
            "shutdown": self.shutdown_states(run_id),
        }

    def end(self, run_id, *, at=None, status="completed"):
        if status not in ("completed", "interrupted"):
            raise ValueError("invalid final status")
        ended = time.time() if at is None else at
        with self._lock, self._db:
            cursor = self._db.execute(
                "UPDATE runs SET ended=?,status=? WHERE id=? AND ended IS NULL",
                (ended, status, run_id),
            )
            if cursor.rowcount != 1:
                raise ValueError("run is missing or already ended")

    def runs(self):
        with self._lock:
            rows = self._db.execute(
                "SELECT id,started,ended,status FROM runs ORDER BY started DESC"
            ).fetchall()
            return [
                dict(zip(("id", "started", "ended", "status"), row)) for row in rows
            ]

    def timeline(self, run_id):
        with self._lock:
            row = self._db.execute(
                "SELECT started,ended,initial,status FROM runs WHERE id=?", (run_id,)
            ).fetchone()
            if row is None:
                raise KeyError(run_id)
            rows = self._db.execute(
                "SELECT id,at,kind,node_id,data FROM events WHERE run_id=? ORDER BY id",
                (run_id,),
            ).fetchall()
            events = [
                {
                    "id": eid,
                    "at": at,
                    "kind": kind,
                    "node_id": node_id,
                    "data": json.loads(data),
                }
                for eid, at, kind, node_id, data in rows
            ]
            return {
                "id": run_id,
                "started": row[0],
                "ended": row[1],
                "initial": json.loads(row[2]),
                "status": row[3],
                "events": events,
                "participants": self.participants(run_id),
                "shutdown": self.shutdown_states(run_id),
            }

    def frame(self, run_id, *, before_event=None, at=None):
        """Rebuild state through an event count or timestamp, ordered by event ID."""
        if before_event is not None and before_event < 0:
            raise ValueError("invalid frame position")
        with self._lock:
            row = self._db.execute(
                "SELECT initial FROM runs WHERE id=?", (run_id,)
            ).fetchone()
            if row is None:
                raise KeyError(run_id)
            query = "SELECT at,kind,node_id,data FROM events WHERE run_id=? ORDER BY id"
            params = [run_id]
            if before_event is not None:
                query += " LIMIT ?"
                params.append(before_event)
            rows = self._db.execute(query, params).fetchall()
        nodes = json.loads(row[0])
        for event_at, kind, node_id, data in rows:
            if at is not None and event_at > at:
                break
            if kind in ("state", "online", "join"):
                nodes[node_id] = json.loads(data)
            elif kind == "offline" and node_id in nodes:
                nodes[node_id]["online"] = False
                nodes[node_id]["peers"] = []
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
        self.shutdown_acks = set()

    def send(self, message):
        with self.lock:
            self.sock.sendall((_json(message) + "\n").encode("utf-8"))

    def close(self):
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()


def _report_state(message):
    node_id = identity(message.get("node_id"))
    instance_id = identity(message.get("instance_id"))
    health = message.get("health")
    peers = message.get("peers")
    if (
        health not in ("healthy", "infected")
        or not isinstance(peers, list)
        or len(peers) > 1024
    ):
        raise ValueError("invalid state report")
    peer_ids = [identity(item) for item in peers]
    if len(set(peer_ids)) != len(peer_ids) or node_id in peer_ids:
        raise ValueError("duplicate or self peer")
    return (
        node_id,
        instance_id,
        {
            "health": health,
            "peers": sorted(peer_ids),
            "online": True,
            "last_seen": time.time(),
        },
    )


class ExperimentAborted(RuntimeError):
    """An unattended experiment could not run; nothing was recorded as active."""


class ObserverService:
    """Report listener, acknowledged run controller, and loopback HTTP replay API."""

    def __init__(
        self,
        *,
        db_path="experiments.sqlite",
        host="127.0.0.1",
        port=7000,
        http_port=7001,
        heartbeat_timeout=15,
        max_nodes=256,
        preflight_quiet_seconds=5,
        start_timeout=3,
    ):
        self.address = endpoint(host, port, allow_zero=True)
        # Nodes report from other networks, but the UI and its control API
        # (start, end, shutdown) are for a local person only: always loopback.
        http_host = host if ipaddress.ip_address(host).is_loopback else "127.0.0.1"
        self.http_address = endpoint(http_host, http_port, allow_zero=True)
        if (
            heartbeat_timeout <= 0
            or max_nodes < 1
            or preflight_quiet_seconds < 0
            or start_timeout <= 0
        ):
            raise ValueError("observer limits and deadlines are invalid")
        self.heartbeat_timeout = heartbeat_timeout
        self.max_nodes = max_nodes
        self.preflight_quiet_seconds = preflight_quiet_seconds
        self.start_timeout = start_timeout
        self.store = ExperimentStore(db_path)
        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        self._nodes = {}
        self._connections = {}
        self._all_connections = set()
        self._handlers = set()
        self._stop = threading.Event()
        self._close_lock = threading.Lock()
        self._listener = None
        self._http = None
        self._accept_thread = None
        self._monitor_thread = None
        self._http_thread = None
        self._active_run = None
        self._starting = None
        self._late_pending = {}
        self._last_join = time.monotonic()
        self._last_ui_request = time.monotonic()
        self._last_start_error = None
        self.control_token = uuid.uuid4().hex
        self.shutdown_requested = threading.Event()
        self._phase = "idle"
        self._ending_run = None
        self._activity = deque()
        self._activity_limit = 10000
        self._activity_cursor = 0
        self._activity_dropped = 0

    def start(self):
        if self._stop.is_set():
            raise RuntimeError("observer is closed")
        if self._listener is not None:
            return
        family = socket.AF_INET6 if ":" in self.address[0] else socket.AF_INET
        listener = socket.socket(family, socket.SOCK_STREAM)
        try:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(self.address)
            listener.listen(self.max_nodes)
            listener.settimeout(0.2)
            http = ThreadingHTTPServer(self.http_address, self._http_handler())
            http.daemon_threads = True
        except Exception:
            listener.close()
            raise
        self._listener, self._http = listener, http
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
            except TimeoutError:
                continue
            except OSError:
                break
            with self._lock:
                if len(self._all_connections) >= self.max_nodes:
                    sock.close()
                    continue
                connection = _NodeConnection(sock)
                self._all_connections.add(connection)
                thread = threading.Thread(
                    target=self._serve_node, args=(connection,), daemon=True
                )
                self._handlers.add(thread)
                try:
                    thread.start()
                except RuntimeError:
                    self._handlers.discard(thread)
                    self._all_connections.discard(connection)
                    connection.close()

    def _serve_node(self, connection):
        sock = connection.sock
        sock.settimeout(0.3)
        data = bytearray()
        registration_deadline = time.monotonic() + 3
        try:
            while not self._stop.is_set():
                if (
                    connection.node_id is None
                    and time.monotonic() >= registration_deadline
                ):
                    raise ValueError("observer registration timed out")
                try:
                    chunk = sock.recv(4096)
                except TimeoutError:
                    continue
                if not chunk:
                    break
                data.extend(chunk)
                while b"\n" in data:
                    line, _, rest = data.partition(b"\n")
                    data = bytearray(rest)
                    if len(line) > MAX_REPORT_BYTES:
                        raise ValueError("report frame too large")
                    message = json.loads(line.decode("utf-8"))
                    if not isinstance(message, dict):
                        raise ValueError("report must be an object")
                    self._process_report(connection, message)
                if len(data) > MAX_REPORT_BYTES:
                    raise ValueError("report frame too large")
        except (OSError, ValueError, UnicodeError):
            logger.debug("observer node connection closed", exc_info=True)
        finally:
            connection.close()
            with self._condition:
                self._all_connections.discard(connection)
                self._handlers.discard(threading.current_thread())
                if (
                    connection.node_id is not None
                    and self._connections.get(connection.node_id) is connection
                ):
                    self._connections.pop(connection.node_id, None)
                    self._mark_offline(connection.node_id, connection.instance_id)
                if (
                    self._starting is not None
                    and connection.instance_id in self._starting["sent"]
                ):
                    if self._starting["phase"] == "ack":
                        self._starting["error"] = (
                            f"node {connection.node_id} disconnected during start"
                        )
                self._late_pending.pop(connection.instance_id, None)
                if connection.instance_id is not None:
                    run_id = self._instance_run(connection.instance_id)
                    if run_id:
                        self.store.record(run_id, "offline", connection.node_id, {})
                        self.store.connection_closed(run_id, connection.instance_id)
                self._condition.notify_all()

    def _instance_run(self, instance_id):
        """Resolve the run owned by this instance, not a newer run by another node."""
        for run_id in (self._ending_run, self._active_run):
            if run_id and any(
                p["instance_id"] == instance_id for p in self.store.participants(run_id)
            ):
                return run_id
        return self.store.participant_run(instance_id)

    def _send_start(self, connection, run_id, *, initial=False):
        """Send only to a registered instance; caller holds the condition lock."""
        if initial:
            self._starting["waiting"].add(connection.instance_id)
            self._starting["sent"][connection.instance_id] = connection
        else:
            self._late_pending[connection.instance_id] = run_id
        try:
            connection.send({"type": "start_run", "run_id": run_id})
        except OSError:
            if initial:
                self._starting["error"] = (
                    f"could not deliver start to {connection.node_id}"
                )
            else:
                self._late_pending.pop(connection.instance_id, None)
            connection.close()

    def _process_report(self, connection, message):
        kind = message.get("type")
        if kind == "register":
            if connection.node_id is not None:
                raise ValueError("duplicate registration")
            node_id, instance_id, state = _report_state(message)
            with self._condition:
                old = self._connections.get(node_id)
                if old is not None:
                    old.close()
                connection.node_id, connection.instance_id = node_id, instance_id
                self._connections[node_id] = connection
                self._update_state(node_id, instance_id, state)
                self._last_join = time.monotonic()
                ended_run = self.store.participant_run(instance_id)
                if ended_run is not None:
                    connection.send({"type": "terminate", "run_id": ended_run})
                    previous = next(
                        (
                            p
                            for p in self.store.participants(ended_run)
                            if p["instance_id"] == instance_id
                        ),
                        None,
                    )
                    if (
                        previous is not None
                        and previous["termination"] != "acknowledged"
                    ):
                        self.store.termination(ended_run, instance_id, "sent")
                elif self._starting is not None and self._starting["phase"] == "ack":
                    self._send_start(connection, self._starting["id"], initial=True)
                elif self._active_run is not None:
                    self._send_start(connection, self._active_run)
                self._condition.notify_all()
            return
        if connection.node_id is None:
            raise ValueError("register before reporting")
        if self._connections.get(connection.node_id) is not connection:
            raise ValueError("stale node connection")
        if kind == "state":
            node_id, instance_id, state = _report_state(message)
            if (node_id, instance_id) != (connection.node_id, connection.instance_id):
                raise ValueError("state identity mismatch")
            with self._condition:
                self._update_state(node_id, instance_id, state)
                self._condition.notify_all()
        elif kind == "heartbeat":
            with self._condition:
                state = self._nodes[connection.node_id]
                was_offline = not state["online"]
                state["last_seen"] = time.time()
                state["online"] = True
                if was_offline:
                    self._record_if_participant("online", connection.node_id, state)
        elif kind == "start_ack":
            run_id = message.get("run_id")
            accepted = message.get("accepted")
            if not isinstance(run_id, str) or type(accepted) is not bool:
                raise ValueError("invalid start acknowledgement")
            with self._condition:
                starting = self._starting
                instance_id = connection.instance_id
                if (
                    starting is not None
                    and starting["phase"] == "ack"
                    and starting["id"] == run_id
                ):
                    if instance_id in starting["waiting"]:
                        starting["waiting"].remove(instance_id)
                        if accepted:
                            starting["accepted"].add(instance_id)
                        else:
                            starting["error"] = (
                                f"node {connection.node_id} rejected start"
                            )
                    self._condition.notify_all()
                elif (
                    self._active_run == run_id
                    and self._late_pending.get(instance_id) == run_id
                ):
                    self._late_pending.pop(instance_id, None)
                    if accepted:
                        already_known = any(
                            p["instance_id"] == instance_id
                            for p in self.store.participants(run_id)
                        )
                        self.store.add_participant(
                            run_id, connection.node_id, instance_id
                        )
                        kind = "state" if already_known else "join"
                        self._record_if_participant(
                            kind, connection.node_id, self._nodes[connection.node_id]
                        )
                    self._condition.notify_all()
        elif kind == "terminate_ack":
            run_id = message.get("run_id")
            if not isinstance(run_id, str):
                raise ValueError("invalid termination acknowledgement")
            with self._condition:
                if any(
                    p["instance_id"] == connection.instance_id
                    for p in self.store.participants(run_id)
                ):
                    self.store.termination(
                        run_id, connection.instance_id, "acknowledged"
                    )
                    self._condition.notify_all()
        elif kind == "shutdown_ack":
            run_id = message.get("run_id")
            if not isinstance(run_id, str):
                raise ValueError("invalid shutdown acknowledgement")
            with self._condition:
                connection.shutdown_acks.add(run_id)
                if self._ending_run == run_id and any(
                    p["instance_id"] == connection.instance_id
                    for p in self.store.participants(run_id)
                ):
                    self.store.termination(
                        run_id, connection.instance_id, "acknowledged"
                    )
                self._condition.notify_all()
        elif kind == "activity":
            if message.get("instance_id") != connection.instance_id:
                raise ValueError("activity identity mismatch")
            run_id = message.get("run_id")
            data = message.get("data")
            if run_id is not None and (
                not isinstance(run_id, str) or len(run_id) > 128
            ):
                raise ValueError("invalid activity run")
            if not isinstance(data, dict) or not isinstance(data.get("event"), str):
                raise ValueError("invalid activity")
            with self._condition:
                self._add_activity(
                    connection.node_id, connection.instance_id, run_id, data
                )
        else:
            raise ValueError("unknown report")

    def _add_activity(self, node_id, instance_id, run_id, data):
        # Validate before live buffering or persistence, including direct callers.
        from protocol.activity import observer_metadata

        data = observer_metadata(data)
        with self._condition:
            self._activity_cursor += 1
            entry = {
                "id": self._activity_cursor,
                "at": time.time(),
                "node_id": node_id,
                "instance_id": instance_id,
                "run_id": run_id,
                "data": data,
            }
            if len(self._activity) >= self._activity_limit:
                self._activity.popleft()
            self._activity.append(entry)
            if run_id is not None:
                if run_id in (self._active_run, self._ending_run) and any(
                    p["instance_id"] == instance_id
                    for p in self.store.participants(run_id)
                ):
                    self.store.record(
                        run_id,
                        "activity",
                        node_id,
                        {"instance_id": instance_id, **data},
                        at=entry["at"],
                    )
                else:
                    self._activity_dropped += 1

    def activity_after(self, cursor=0, *, limit=200):
        if cursor < 0:
            raise ValueError("invalid cursor")
        with self._condition:
            limit = max(1, min(int(limit), 1000))
            oldest = (
                self._activity[0]["id"] if self._activity else self._activity_cursor + 1
            )
            gap = max(0, oldest - cursor - 1)
            events = [entry for entry in self._activity if entry["id"] > cursor][:limit]
            return {
                "events": deepcopy(events),
                "cursor": events[-1]["id"] if events else max(cursor, oldest - 1),
                "gap": gap,
                "dropped_late": self._activity_dropped,
                "has_more": bool(events and events[-1]["id"] < self._activity_cursor),
            }

    def _record_if_participant(self, kind, node_id, state):
        if self._active_run is None:
            return
        instance_id = self._nodes[node_id]["instance_id"]
        if any(
            p["instance_id"] == instance_id
            for p in self.store.participants(self._active_run)
        ):
            payload = {
                key: value for key, value in state.items() if key != "instance_id"
            }
            self.store.record(self._active_run, kind, node_id, payload)

    def _update_state(self, node_id, instance_id, state):
        prior = self._nodes.get(node_id)
        state["instance_id"] = instance_id
        self._nodes[node_id] = state
        if prior is None or any(
            prior.get(key) != state.get(key)
            for key in ("health", "peers", "online", "instance_id")
        ):
            self._record_if_participant("state", node_id, state)

    def _mark_offline(self, node_id, instance_id=None):
        state = self._nodes.get(node_id)
        if (
            state
            and state["online"]
            and (instance_id is None or state["instance_id"] == instance_id)
        ):
            state["online"] = False
            state["peers"] = []
            state["offline_since"] = time.monotonic()

    def _monitor(self):
        while not self._stop.wait(0.25):
            with self._condition:
                for node_id, state in list(self._nodes.items()):
                    if (
                        state["online"]
                        and time.time() - state["last_seen"] > self.heartbeat_timeout
                    ):
                        self._mark_offline(node_id)
                        connection = self._connections.get(node_id)
                        if connection is not None:
                            connection.close()
                    if (
                        not state["online"]
                        and time.monotonic() - state.get("offline_since", float("inf"))
                        >= 2
                    ):
                        self._nodes.pop(node_id, None)

    def live_state(self):
        with self._condition:
            nodes = {
                node_id: {
                    key: value
                    for key, value in state.items()
                    if key not in ("instance_id", "offline_since")
                }
                for node_id, state in self._nodes.items()
            }
            phase = self._starting["phase"] if self._starting is not None else None
            remaining = None
            if phase == "preflight":
                remaining = max(
                    0,
                    self.preflight_quiet_seconds - (time.monotonic() - self._last_join),
                )
            return {
                "nodes": deepcopy(nodes),
                "active_run": self._active_run,
                "start_phase": phase,
                "preflight_remaining": remaining,
                "start_error": self._last_start_error,
                "phase": self._phase,
                "activity_dropped_late": self._activity_dropped,
            }

    def preflight_connected_nodes(self):
        """Wait for connected membership to remain stable for five seconds.

        This takes whoever is connected. An unattended experiment first checks
        the connected nodes against its expected list in ``run_unattended``.
        """
        with self._condition:
            if not any(state["online"] for state in self._nodes.values()):
                raise RuntimeError("no connected nodes for experiment")
            deadline = time.monotonic() + max(30, self.preflight_quiet_seconds * 4)
            while True:
                if self._stop.is_set() or self._phase == "shutting_down":
                    raise RuntimeError("observer is closing")
                remaining = self.preflight_quiet_seconds - (
                    time.monotonic() - self._last_join
                )
                if remaining <= 0:
                    break
                if time.monotonic() >= deadline:
                    raise RuntimeError("preflight did not stabilize")
                self._condition.wait(
                    timeout=min(remaining, deadline - time.monotonic())
                )
            snapshot = {
                node_id: (state["instance_id"], self._connections.get(node_id))
                for node_id, state in self._nodes.items()
                if state["online"]
            }
            snapshot = {
                node_id: (instance, connection)
                for node_id, (instance, connection) in snapshot.items()
                if connection is not None and connection.instance_id == instance
            }
            if not snapshot:
                raise RuntimeError("no connected nodes for experiment")
            return snapshot

    def start_run(self):
        with self._condition:
            if (
                self._phase != "idle"
                or self._active_run is not None
                or self._starting is not None
            ):
                raise RuntimeError("an experiment is already active or starting")
            if self._stop.is_set():
                raise RuntimeError("observer is closed")
            self._last_start_error = None
            self._starting = {
                "id": uuid.uuid4().hex,
                "phase": "preflight",
                "waiting": set(),
                "sent": {},
                "accepted": set(),
                "error": None,
            }
            self._phase = "starting"
        try:
            snapshot = self.preflight_connected_nodes()
            with self._condition:
                starting = self._starting
                starting["phase"] = "ack"
                for node_id, (instance_id, connection) in snapshot.items():
                    if self._connections.get(node_id) is connection:
                        self._send_start(connection, starting["id"], initial=True)
                deadline = time.monotonic() + self.start_timeout
                while not starting["error"] and starting["waiting"]:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        starting["error"] = "start acknowledgements timed out"
                        break
                    self._condition.wait(timeout=remaining)
                if starting["error"]:
                    raise RuntimeError(starting["error"])
                participants = [
                    (connection.node_id, instance_id)
                    for instance_id, connection in starting["sent"].items()
                    if instance_id in starting["accepted"]
                ]
                if not participants:
                    raise RuntimeError("no nodes accepted experiment start")
                initial = {
                    node_id: {
                        key: value
                        for key, value in self._nodes[node_id].items()
                        if key != "instance_id"
                    }
                    for node_id, _ in participants
                }
                self._active_run = self.store.start(
                    initial, participants, run_id=starting["id"]
                )
                self._starting = None
                self._phase = "active"
                # The run is recorded now, so reports from here on are saved.
                # Initially infected nodes wait for this before they act.
                for instance_id, connection in starting["sent"].items():
                    if instance_id in starting["accepted"]:
                        try:
                            connection.send(
                                {"type": "run_active", "run_id": self._active_run}
                            )
                        except OSError:
                            connection.close()
                return self._active_run
        except Exception as error:
            with self._condition:
                starting = self._starting
                if starting is not None:
                    for connection in starting["sent"].values():
                        try:
                            connection.send(
                                {"type": "terminate", "run_id": starting["id"]}
                            )
                        except OSError:
                            connection.close()
                self._starting = None
                if self._phase != "shutting_down":
                    self._phase = "idle"
                self._last_start_error = str(error)
                self._condition.notify_all()
            raise

    def _not_ready(self, expected, links):
        """Name the expected nodes and links that are not up; caller holds the lock."""
        missing = [
            f"node {name}"
            for name in expected
            if not self._nodes.get(name, {}).get("online")
        ]
        for first, second in links:
            if second not in self._nodes.get(first, {}).get(
                "peers", ()
            ) or first not in self._nodes.get(second, {}).get("peers", ()):
                missing.append(f"link {first}-{second}")
        return missing

    def run_unattended(
        self, expected, *, links=(), join_timeout=60, duration=60, settle=1.0
    ):
        """Run one whole experiment with no person involved.

        Start only when every expected node is online and every expected link
        is connected in both directions; a partial set never runs. End when
        every expected node is infected or after ``duration`` seconds,
        whichever is first. Returns ``(run_id, reason)``.
        """
        expected = list(expected)
        deadline = time.monotonic() + join_timeout
        with self._condition:
            while missing := self._not_ready(expected, links):
                remaining = deadline - time.monotonic()
                if remaining <= 0 or self._stop.is_set():
                    raise ExperimentAborted(
                        "not ready at the join deadline; missing: " + ", ".join(missing)
                    )
                self._condition.wait(timeout=min(remaining, 0.5))
        try:
            run_id = self.start_run()
        except RuntimeError as error:
            raise ExperimentAborted(f"experiment did not start: {error}") from error
        absent = set(expected) - {
            p["node_id"] for p in self.store.participants(run_id)
        }
        if absent:
            reason = "aborted"
        else:
            end = time.monotonic() + duration
            with self._condition:
                while True:
                    if all(
                        self._nodes.get(name, {}).get("health") == "infected"
                        for name in expected
                    ):
                        reason = "all_infected"
                        break
                    remaining = end - time.monotonic()
                    if remaining <= 0:
                        reason = "duration"
                        break
                    if self._stop.is_set():
                        reason = "interrupted"
                        break
                    self._condition.wait(timeout=min(remaining, 0.5))
            if reason == "all_infected":
                # Let the last acknowledgements arrive before the run closes.
                self._stop.wait(settle)
        self.store.record(run_id, "ended", None, {"reason": reason})
        self.end_run(run_id)
        if absent:
            raise ExperimentAborted(
                "nodes left while the experiment started: " + ", ".join(sorted(absent))
            )
        return run_id, reason

    def end_run(self, run_id, *, timeout=2):
        with self._condition:
            if run_id != self._active_run:
                raise ValueError("run is not active")
            self._phase = "ending"
            self._ending_run = run_id
            # A node that joined after activation must also receive termination.
            for node_id, connection in self._connections.items():
                state = self._nodes.get(node_id)
                if state and state["online"]:
                    self.store.add_participant(run_id, node_id, connection.instance_id)
            self.store.end(run_id)
            self._active_run = None
            self._late_pending.clear()
            for participant in self.store.participants(run_id):
                connection = self._connections.get(participant["node_id"])
                if (
                    connection is None
                    or connection.instance_id != participant["instance_id"]
                ):
                    self.store.termination(
                        run_id, participant["instance_id"], "unreachable"
                    )
                    continue
                try:
                    connection.send({"type": "terminate", "run_id": run_id})
                    self.store.termination(run_id, participant["instance_id"], "sent")
                except OSError:
                    self.store.termination(
                        run_id, participant["instance_id"], "unreachable"
                    )
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if all(
                    p["termination"] != "sent" for p in self.store.participants(run_id)
                ):
                    break
                self._condition.wait(timeout=max(0, deadline - time.monotonic()))
            for participant in self.store.participants(run_id):
                if participant["termination"] == "sent":
                    self.store.termination(
                        run_id, participant["instance_id"], "timed_out"
                    )
            result = {
                "id": run_id,
                "participants": {
                    p["node_id"]: p["termination"]
                    for p in self.store.participants(run_id)
                },
                "shutdown": self.store.shutdown_states(run_id),
            }
            self._ending_run = None
            if self._phase != "shutting_down":
                self._phase = "idle"
            return result

    def shutdown(self, *, timeout=2):
        """Request every connected node to stop, then signal the CLI after the reply."""
        with self._condition:
            self._phase = "shutting_down"
            if self._starting is not None:
                self._starting["error"] = "observer is shutting down"
            if self._active_run is not None:
                self.store.end(self._active_run, status="interrupted")
                self._ending_run = self._active_run
                self._active_run = None
            shutdown_run = self._ending_run
            targets = tuple(self._connections.values())
            reachable = []
            unreachable = [
                node_id for node_id, state in self._nodes.items() if not state["online"]
            ]
            for connection in targets:
                run_id = shutdown_run or uuid.uuid4().hex
                try:
                    connection.send({"type": "shutdown", "run_id": run_id})
                    reachable.append((connection, run_id))
                    if shutdown_run and any(
                        p["instance_id"] == connection.instance_id
                        for p in self.store.participants(run_id)
                    ):
                        self.store.termination(run_id, connection.instance_id, "sent")
                except OSError:
                    unreachable.append(connection.node_id)
                    connection.close()
            self._condition.notify_all()
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if all(
                    run_id in connection.shutdown_acks
                    or connection not in self._all_connections
                    for connection, run_id in reachable
                ):
                    break
                self._condition.wait(timeout=max(0, deadline - time.monotonic()))
            acknowledged = []
            timed_out = []
            for connection, run_id in reachable:
                if run_id in connection.shutdown_acks:
                    acknowledged.append(connection.node_id)
                elif connection not in self._all_connections:
                    # Socket closure is observed separately from acknowledgement.
                    pass
                else:
                    timed_out.append(connection.node_id)
            if shutdown_run:
                for participant in self.store.participants(shutdown_run):
                    if participant["termination"] == "pending":
                        self.store.termination(
                            shutdown_run, participant["instance_id"], "unreachable"
                        )
                    elif participant["termination"] == "sent":
                        self.store.termination(
                            shutdown_run, participant["instance_id"], "timed_out"
                        )
            result = {
                "reachable": [c.node_id for c, _ in reachable],
                "acknowledged": acknowledged,
                "timed_out": timed_out,
                "unreachable": sorted(set(unreachable)),
                "disconnected": [
                    c.node_id for c, _ in reachable if c not in self._all_connections
                ],
            }
            return result

    def ui_idle_seconds(self):
        """Seconds since the last HTTP request from the UI (or since construction)."""
        return time.monotonic() - self._last_ui_request

    def _http_handler(self):
        service = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def parse_request(self):
                # Any UI request (the page polls every second) proves a window is open.
                service._last_ui_request = time.monotonic()
                return super().parse_request()

            def respond(self, status, value):
                body = _json(value).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                parsed = urlparse(self.path)
                path = parsed.path
                query = parse_qs(parsed.query)
                if path == "/":
                    body = (
                        Path(__file__)
                        .with_name("observer_ui.html")
                        .read_text()
                        .replace("__OBSERVER_TOKEN__", service.control_token)
                        .encode()
                    )
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif path == "/api/state":
                    self.respond(200, service.live_state())
                elif path == "/api/experiments":
                    self.respond(200, service.store.runs())
                elif path == "/api/activity":
                    try:
                        self.respond(
                            200,
                            service.activity_after(
                                int(query.get("after", ["0"])[0]),
                                limit=int(query.get("limit", ["200"])[0]),
                            ),
                        )
                    except ValueError:
                        self.respond(400, {"error": "invalid cursor or limit"})
                elif path.startswith("/api/experiments/"):
                    parts = path.strip("/").split("/")
                    if len(parts) not in (3, 4):
                        return self.respond(404, {"error": "not found"})
                    try:
                        run_id = parts[2]
                        if len(parts) == 3:
                            value = service.store.timeline(run_id)
                        elif parts[3] == "meta":
                            value = service.store.run_metadata(run_id)
                        elif parts[3] == "events":
                            value = service.store.events_page(
                                run_id,
                                after=int(query.get("after", ["0"])[0]),
                                limit=int(query.get("limit", ["200"])[0]),
                            )
                        elif parts[3] == "frame":
                            value = service.store.frame(
                                run_id, before_event=int(query.get("before", ["0"])[0])
                            )
                        else:
                            return self.respond(404, {"error": "not found"})
                        self.respond(200, value)
                    except KeyError:
                        self.respond(404, {"error": "run not found"})
                    except ValueError:
                        self.respond(400, {"error": "invalid cursor or frame"})
                else:
                    self.respond(404, {"error": "not found"})

            def do_POST(self):
                path = urlparse(self.path).path
                if self.headers.get("X-Observer-Token") != service.control_token:
                    return self.respond(403, {"error": "invalid observer token"})
                try:
                    if path == "/api/experiments":
                        self.respond(201, {"id": service.start_run()})
                    elif path.startswith("/api/experiments/") and path.endswith("/end"):
                        self.respond(200, service.end_run(path.split("/")[-2]))
                    elif path == "/api/shutdown":
                        result = service.shutdown()
                        self.respond(200, result)
                        self.wfile.flush()
                        service.shutdown_requested.set()
                        threading.Thread(target=service.close, daemon=True).start()
                    else:
                        self.respond(404, {"error": "not found"})
                except (RuntimeError, ValueError) as error:
                    self.respond(409, {"error": str(error)})

        return Handler

    def close(self):
        with self._close_lock:
            self._close_impl()

    def _close_impl(self):
        with self._condition:
            if self._stop.is_set():
                return
            self._stop.set()
            self.shutdown_requested.set()
            if self._starting is not None:
                self._starting["error"] = "observer is closing"
            if self._active_run is not None:
                run_id = self._active_run
                self.store.end(run_id, status="interrupted")
                self._active_run = None
                for participant in self.store.participants(run_id):
                    connection = self._connections.get(participant["node_id"])
                    if (
                        connection is not None
                        and connection.instance_id == participant["instance_id"]
                    ):
                        try:
                            connection.send({"type": "terminate", "run_id": run_id})
                            self.store.termination(
                                run_id, participant["instance_id"], "sent"
                            )
                        except OSError:
                            self.store.termination(
                                run_id, participant["instance_id"], "unreachable"
                            )
                    else:
                        self.store.termination(
                            run_id, participant["instance_id"], "unreachable"
                        )
            self._condition.notify_all()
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
        for thread in (
            *handlers,
            self._accept_thread,
            self._monitor_thread,
            self._http_thread,
        ):
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout=2)
        self.store.close()


def _positive_seconds(value):
    seconds = float(value)
    if not 0 < seconds < float("inf"):
        raise argparse.ArgumentTypeError("must be a positive number of seconds")
    return int(seconds) if seconds.is_integer() else seconds


def _non_negative_seconds(value):
    seconds = float(value)
    if not 0 <= seconds < float("inf"):
        raise argparse.ArgumentTypeError("must be zero or a positive number of seconds")
    return int(seconds) if seconds.is_integer() else seconds


def _link(value):
    first, _, second = value.partition(":")
    if not first or not second or ":" in second:
        raise argparse.ArgumentTypeError("a link is written NODE:NODE")
    return first, second


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Observer: live view, unattended experiments, and saved replay"
    )
    parser.add_argument(
        "--db", default="experiments.sqlite", help="SQLite history file"
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        metavar="IP",
        help="address for node reports (0.0.0.0 inside the observer container); "
        "the UI always stays on loopback",
    )
    parser.add_argument("--report-port", type=int, default=7000)
    parser.add_argument("--http-port", type=int, default=7001)
    parser.add_argument(
        "--idle-exit",
        type=_non_negative_seconds,
        default=0,
        metavar="SECONDS",
        help="exit when the UI has made no request for this long (replay; 0 = never)",
    )
    parser.add_argument(
        "--no-open-ui", action="store_true", help="do not open the desktop browser"
    )
    parser.add_argument(
        "--auto",
        action="store_true",
        help="run one experiment with no person: start when every expected node "
        "and link is up, end by itself, then exit",
    )
    parser.add_argument("--expect-node", action="append", default=[], metavar="NODE")
    parser.add_argument(
        "--expect-link", action="append", default=[], type=_link, metavar="NODE:NODE"
    )
    parser.add_argument("--join-timeout", type=_positive_seconds, default=60)
    parser.add_argument("--duration", type=_positive_seconds, default=60)
    args = parser.parse_args(argv)
    try:
        allow_addresses([args.host])
    except ValueError as error:
        parser.error(str(error))
    if args.auto and not args.expect_node:
        parser.error("--auto needs at least one --expect-node")
    for link in args.expect_link:
        for name in link:
            if name not in args.expect_node:
                parser.error(f"--expect-link names {name}, which is not an --expect-node")
    return args


EXIT_ABORTED = 3


def main(argv=None):
    args = parse_args(argv)
    observer = ObserverService(
        db_path=args.db,
        host=args.host,
        port=args.report_port,
        http_port=args.http_port,
    )
    try:
        observer.start()
        if args.auto:
            try:
                run_id, reason = observer.run_unattended(
                    args.expect_node,
                    links=args.expect_link,
                    join_timeout=args.join_timeout,
                    duration=args.duration,
                )
                print(f"Experiment {run_id} ended: {reason}", flush=True)
                return 0
            except ExperimentAborted as error:
                logger.error("experiment aborted: %s", error)
                return EXIT_ABORTED
            finally:
                observer.shutdown()
        url = f"http://{observer.http_address[0]}:{observer.http_address[1]}/"
        print(f"Observer UI: {url}", flush=True)
        if not args.no_open_ui and not any(
            os.environ.get(name)
            for name in (
                "REMOTE_CONTAINERS",
                "DEVCONTAINER",
                "VSCODE_REMOTE_CONTAINERS_SESSION",
            )
        ):
            try:
                webbrowser.open(url)
            except Exception:
                logger.debug("could not open browser", exc_info=True)
        if args.idle_exit:
            print(f"Exits after {args.idle_exit:g} s with no UI open (--idle-exit).", flush=True)
        while not observer.shutdown_requested.wait(timeout=1):
            if args.idle_exit and observer.ui_idle_seconds() >= args.idle_exit:
                print(f"No UI request for {args.idle_exit:g} s; exiting.", flush=True)
                break
        return 0
    except KeyboardInterrupt:
        return 0
    finally:
        observer.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(main())
