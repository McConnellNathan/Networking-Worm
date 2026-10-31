"""Opt-in loopback tests for observer reports, run controls, and replay."""
import json
import socket
import threading
import time
from urllib.request import urlopen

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


def test_observer_tracks_infection_and_stops_late_joiners(tmp_path):
    from node import Node
    from observer import ObserverService

    observer = ObserverService(db_path=tmp_path / 'runs.sqlite', port=0, http_port=0,
                               heartbeat_timeout=1, preflight_quiet_seconds=.05)
    observer.start()
    target = Node('target', port=0, allowed_node_ids=['source'], observer=observer.address)
    source = None
    outsider = Node('outsider', port=0, observer=observer.address)
    try:
        target.start()
        source = Node('source', port=0, peers=[target.server.address], observer=observer.address)
        source.start()
        eventually(lambda: len(observer.live_state()['nodes']) == 2)
        run = observer.start_run()
        assert {p['node_id'] for p in observer.store.participants(run)} == {'source', 'target'}
        outsider.start()
        eventually(lambda: any(p['node_id'] == 'outsider' for p in observer.store.participants(run)))
        source.send_infection('target')
        eventually(lambda: observer.live_state()['nodes']['target']['health'] == 'infected')
        result = observer.end_run(run, timeout=2)
        assert result['participants'] == {'source': 'acknowledged', 'target': 'acknowledged',
                                          'outsider': 'acknowledged'}
        eventually(lambda: all(n.stop_requested.is_set() for n in (source, target, outsider)))
        assert observer.store.frame(run)['target']['health'] == 'infected'
        assert all(not state['process_exit_confirmed'] for state in result['shutdown'])
    finally:
        outsider.close()
        if source is not None:
            source.close()
        target.close()
        observer.close()


def test_http_lists_saved_runs_and_replay_after_restart(tmp_path):
    from node import Node
    from observer import ObserverService

    db = tmp_path / 'runs.sqlite'
    observer = ObserverService(db_path=db, port=0, http_port=0, preflight_quiet_seconds=.02)
    observer.start()
    node = Node('node-1', port=0, observer=observer.address)
    try:
        node.start()
        eventually(lambda: observer.live_state()['nodes'].get('node-1', {}).get('online'))
        run = observer.start_run()
        observer.end_run(run)
    finally:
        node.close()
        observer.close()

    reopened = ObserverService(db_path=db, port=0, http_port=0)
    try:
        reopened.start()
        base = f'http://{reopened.http_address[0]}:{reopened.http_address[1]}'
        with urlopen(base + '/api/experiments', timeout=2) as response:
            runs = json.load(response)
        with urlopen(base + f'/api/experiments/{run}', timeout=2) as response:
            timeline = json.load(response)
        assert runs[0]['id'] == run
        assert timeline['id'] == run
        assert timeline['status'] == 'completed'
        assert timeline['ended'] is not None
        with urlopen(base + '/', timeout=2) as response:
            html = response.read()
            assert b'Experiments' in html and b'Network Observer' in html
    finally:
        reopened.close()


def test_quiet_preflight_resets_when_another_node_joins(tmp_path):
    from node import Node
    from observer import ObserverService

    observer = ObserverService(db_path=tmp_path / 'runs.sqlite', port=0, http_port=0,
                               preflight_quiet_seconds=.25)
    observer.start()
    a = Node('a', port=0, observer=observer.address)
    b = Node('b', port=0, observer=observer.address)
    error = []
    finished = []
    try:
        a.start()
        eventually(lambda: observer.live_state()['nodes'].get('a', {}).get('online'))
        start = time.monotonic()
        thread = threading.Thread(target=lambda: _record_start(observer, finished, error))
        thread.start()
        time.sleep(.13)
        b.start()
        thread.join(timeout=3)
        assert not thread.is_alive()
        assert not error
        assert time.monotonic() - start >= .30
        assert {p['node_id'] for p in observer.store.participants(finished[0])} == {'a', 'b'}
        observer.end_run(finished[0])
    finally:
        a.close()
        b.close()
        observer.close()


def _record_start(observer, finished, errors):
    try:
        finished.append(observer.start_run())
    except Exception as error:
        errors.append(error)


def test_missing_start_ack_aborts_without_creating_run(tmp_path):
    from observer import ObserverService

    observer = ObserverService(db_path=tmp_path / 'runs.sqlite', port=0, http_port=0,
                               preflight_quiet_seconds=.01, start_timeout=.1)
    observer.start()
    sock = socket.create_connection(observer.address, timeout=1)
    sock.settimeout(1)
    try:
        sock.sendall(json.dumps({'type': 'register', 'node_id': 'silent',
                                 'instance_id': 'silent-1', 'health': 'healthy', 'peers': []}).encode() + b'\n')
        eventually(lambda: observer.live_state()['nodes'].get('silent', {}).get('online'))
        with pytest.raises(RuntimeError, match='timed out'):
            observer.start_run()
        assert observer.store.runs() == []
        assert observer.live_state()['start_error']
    finally:
        sock.close()
        observer.close()


def test_idle_peer_failure_removes_observer_edge(tmp_path):
    from node import Node
    from observer import ObserverService

    observer = ObserverService(db_path=tmp_path / 'runs.sqlite', port=0, http_port=0)
    observer.start()
    target = Node('target', port=0, allowed_node_ids=['source'])
    source = None
    try:
        target.start()
        source = Node('source', port=0, peers=[target.server.address], observer=observer.address)
        source._peer_interval = .05
        source.start()
        eventually(lambda: observer.live_state()['nodes'].get('source', {}).get('peers') == ['target'])
        target.close()
        eventually(lambda: observer.live_state()['nodes']['source']['peers'] == [])
    finally:
        if source is not None:
            source.close()
        target.close()
        observer.close()
