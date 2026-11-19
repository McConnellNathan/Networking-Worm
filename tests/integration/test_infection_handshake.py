"""Opt-in loopback checks: an infected node acts only after the observer records it.

Without this handshake a node could infect its neighbours before the observer
saved its own infection, so a replay would show an infection coming from a
healthy node.
"""
import json
import socket
import threading
import time

import pytest

pytestmark = pytest.mark.local_integration


def eventually(predicate, timeout=4):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(.02)
    raise AssertionError('condition did not become true')


class StandInObserver:
    """Accept one node connection, collect its reports, and ack only on request."""

    def __init__(self):
        self.listener = socket.create_server(('127.0.0.1', 0))
        self.address = self.listener.getsockname()
        self.reports, self.connection = [], None
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        self.connection, _ = self.listener.accept()
        buffer = b''
        while True:
            try:
                chunk = self.connection.recv(4096)
            except OSError:
                return
            if not chunk:
                return
            buffer += chunk
            while b'\n' in buffer:
                line, buffer = buffer.split(b'\n', 1)
                self.reports.append(json.loads(line))

    def states(self):
        return [r for r in self.reports if r['type'] in ('register', 'state')]

    def ack(self, report):
        self.connection.sendall(json.dumps({'type': 'state_ack', 'seq': report['seq']}).encode() + b'\n')

    def close(self):
        if self.connection is not None:
            self.connection.close()
        self.listener.close()


class RecordingInfection:
    def __init__(self):
        self.ran = threading.Event()

    def on_infected(self, node):
        self.ran.set()


def test_infection_waits_for_the_observer_to_acknowledge_the_infected_state():
    from node import Node

    observer = StandInObserver()
    infection = RecordingInfection()
    node = Node('a', port=0, observer=observer.address, infection=infection,
                background_interval=None)
    try:
        node.start()
        [register] = eventually(observer.states)
        observer.ack(register)  # A healthy state ack must not release the infection.
        node._infect('b')
        infected = eventually(lambda: [s for s in observer.states() if s['health'] == 'infected'])
        assert infected[-1]['infected_by'] == 'b'
        assert all(isinstance(s['seq'], int) for s in observer.states())
        assert not infection.ran.wait(.4), 'infection ran before the observer recorded it'
        observer.ack(infected[-1])
        assert infection.ran.wait(2)
    finally:
        node.close()
        observer.close()


def test_a_stopping_node_never_runs_an_unrecorded_infection():
    from node import Node

    observer = StandInObserver()
    infection = RecordingInfection()
    node = Node('a', port=0, observer=observer.address, infection=infection,
                background_interval=None)
    try:
        node.start()
        node._infect(None)
        eventually(lambda: any(s['health'] == 'infected' for s in observer.states()))
        node.request_stop()
        assert not infection.ran.wait(.4)
    finally:
        node.close()
        observer.close()


def test_observer_acknowledges_a_state_only_after_saving_it(tmp_path):
    from observer import ObserverService

    observer = ObserverService(db_path=tmp_path / 'runs.sqlite', port=0, http_port=0,
                               preflight_quiet_seconds=.05)
    observer.start()
    sock = socket.create_connection(observer.address, timeout=5)
    reader = sock.makefile('rb')

    def send(message):
        sock.sendall(json.dumps(message).encode() + b'\n')

    def receive():
        return json.loads(reader.readline())

    state = {'node_id': 'a', 'instance_id': 'i1', 'peers': []}
    try:
        send({'type': 'register', 'health': 'healthy', 'seq': 1, **state})
        assert receive() == {'type': 'state_ack', 'seq': 1}
        runs = []
        starter = threading.Thread(target=lambda: runs.append(observer.start_run()))
        starter.start()
        start = receive()
        assert start['type'] == 'start_run'
        send({'type': 'start_ack', 'run_id': start['run_id'], 'accepted': True})
        assert receive() == {'type': 'run_active', 'run_id': start['run_id']}
        starter.join(5)
        send({'type': 'state', 'health': 'infected', 'infected_by': 'b', 'seq': 2, **state})
        assert receive() == {'type': 'state_ack', 'seq': 2}
        # Already saved when the node hears the acknowledgement.
        saved = [e['data'] for e in observer.store.timeline(runs[0])['events']
                 if e['kind'] == 'state' and e['node_id'] == 'a']
        assert saved[-1]['health'] == 'infected' and saved[-1]['infected_by'] == 'b'
    finally:
        sock.close()
        observer.close()

