"""Opt-in loopback tests for observer reports, run controls, and replay."""
import json
import socket
import subprocess
import sys
import re
import threading
import time
from urllib.request import urlopen
from urllib.request import Request
from urllib.error import HTTPError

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


def test_exit_acknowledges_nonparticipant_node(tmp_path):
    from node import Node
    from observer import ObserverService

    observer = ObserverService(db_path=tmp_path / 'runs.sqlite', port=0, http_port=0)
    observer.start()
    node = Node('outside', port=0, observer=observer.address)
    try:
        node.start()
        eventually(lambda: observer.live_state()['nodes'].get('outside', {}).get('online'))
        result = observer.shutdown(timeout=2)
        assert result['reachable'] == ['outside']
        assert result['acknowledged'] == ['outside']
        assert node.stop_requested.wait(2)
    finally:
        node.close()
        observer.close()


def test_artifact_activity_is_correlated_saved_and_excludes_file_bytes(tmp_path, tls_policy, monkeypatch):
    import base64
    import hashlib
    import importlib.util
    import json
    from unittest.mock import Mock
    from node import Node
    from observer import ObserverService
    from protocol.executor import ExecutionResult

    data = importlib.util.MAGIC_NUMBER + b'\0' * 12 + b'COMPILED_FILE_TRANSFER_SENTINEL'
    path = tmp_path / 'synthetic.pyc'
    path.write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    launch = Mock(return_value=ExecutionResult('success', stdout='observed\n'))
    monkeypatch.setattr('protocol.server.execute_artifact', launch)
    observer = ObserverService(db_path=tmp_path / 'runs.sqlite', port=0, http_port=0,
                               preflight_quiet_seconds=.02)
    observer.start()
    target = Node('b', port=0, allowed_node_ids=['a'], observer=observer.address,
                  trusted_context=tls_policy('b', [('a', ('127.0.0.1', 6000))], {digest}))
    source = None
    try:
        target.start()
        source = Node('a', port=0, peers=[target.server.address], observer=observer.address,
                      trusted_context=tls_policy('a', [('b', target.server.address)], {digest}))
        source.start()
        eventually(lambda: len(observer.live_state()['nodes']) == 2)
        run = observer.start_run()
        assert run != source.trusted_context.run_id
        ack = source.send_artifact('b', path, 'python-pyc')
        launch.assert_not_called()
        source.execute_artifact('b', ack.digest)
        def recorded():
            events = observer.store.timeline(run)['events']
            activity = [event for event in events if event['kind'] == 'activity']
            return activity if len(activity) >= 8 else None
        activity = eventually(recorded)
        execution = [event for event in activity if event['data'].get('stage') == 'execution']
        by_event = {(event['node_id'], event['data']['event']) for event in execution}
        assert ('a', 'sent') in by_event and ('b', 'received') in by_event
        completion = next(event for event in execution if event['node_id'] == 'b'
                          and event['data']['event'] == 'completion')
        assert completion['data']['stdout'] == 'observed\n'
        assert len({event['data']['request_id'] for event in execution}) == 1
        assert {event['data']['transfer_id'] for event in activity} == {ack.request_id}
        payload = json.dumps([observer.activity_after(), observer.store.timeline(run),
                              observer.store.events_page(run), observer.store.frame(run)])
        assert 'COMPILED_FILE_TRANSFER_SENTINEL' not in payload
        assert base64.b64encode(data).decode() not in payload
        assert str(path) not in payload
        observer.end_run(run)
    finally:
        if source is not None:
            source.close()
        target.close()
        observer.close()


def test_http_start_end_require_token_and_exit_during_preflight(tmp_path):
    from node import Node
    from observer import ObserverService

    observer = ObserverService(db_path=tmp_path / 'runs.sqlite', port=0, http_port=0,
                               preflight_quiet_seconds=.3)
    observer.start()
    node = Node('node', port=0, observer=observer.address)
    base = f'http://127.0.0.1:{observer.http_address[1]}'
    def post(path, token=None):
        headers = {'X-Observer-Token': token} if token else {}
        return urlopen(Request(base + path, method='POST', headers=headers), timeout=4)
    try:
        node.start()
        eventually(lambda: observer.live_state()['nodes'].get('node', {}).get('online'))
        with pytest.raises(HTTPError) as denied:
            post('/api/experiments')
        assert denied.value.code == 403
        with post('/api/experiments', observer.control_token) as response:
            run = json.load(response)['id']
        with pytest.raises(HTTPError) as denied:
            post(f'/api/experiments/{run}/end')
        assert denied.value.code == 403
        with post(f'/api/experiments/{run}/end', observer.control_token) as response:
            assert json.load(response)['id'] == run
    finally:
        node.close()
        observer.close()

    another = ObserverService(db_path=tmp_path / 'other.sqlite', port=0, http_port=0,
                              preflight_quiet_seconds=2)
    another.start()
    waiting = Node('waiting', port=0, observer=another.address)
    errors = []
    try:
        waiting.start()
        eventually(lambda: another.live_state()['nodes'].get('waiting', {}).get('online'))
        thread = threading.Thread(target=lambda: _record_start(another, [], errors))
        thread.start()
        eventually(lambda: another.live_state()['phase'] == 'starting')
        result = another.shutdown()
        thread.join(timeout=3)
        assert result['acknowledged'] == ['waiting']
        assert errors and 'closing' in str(errors[0])
        assert another.store.runs() == []
    finally:
        waiting.close()
        another.close()


def test_cli_exits_after_http_shutdown(tmp_path):
    process = subprocess.Popen([sys.executable, 'observer.py', '--db', str(tmp_path / 'cli.sqlite'),
                                '--report-port', '0', '--http-port', '0', '--no-open-ui'],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        line = process.stdout.readline()
        assert line.startswith('Observer UI: ')
        url = line.split(': ', 1)[1].strip()
        with urlopen(url, timeout=2) as response:
            html = response.read().decode()
        token = re.search(r"const observerToken = '([0-9a-f]+)'", html).group(1)
        with urlopen(Request(url + 'api/shutdown', method='POST',
                             headers={'X-Observer-Token': token}), timeout=4) as response:
            assert json.load(response)['reachable'] == []
        assert process.wait(timeout=4) == 0
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=4)
        process.stdout.close()
        process.stderr.close()


def test_start_is_blocked_while_end_waits_for_termination(tmp_path):
    from observer import ObserverService

    observer = ObserverService(db_path=tmp_path / 'runs.sqlite', port=0, http_port=0,
                               preflight_quiet_seconds=.01)
    observer.start()
    sock = socket.create_connection(observer.address, timeout=1)
    sock.settimeout(2)
    sock.sendall(json.dumps({'type': 'register', 'node_id': 'silent', 'instance_id': 'silent-1',
                             'health': 'healthy', 'peers': []}).encode() + b'\n')
    def answer_start():
        line = sock.makefile('rb').readline()
        command = json.loads(line)
        sock.sendall(json.dumps({'type': 'start_ack', 'run_id': command['run_id'],
                                 'accepted': True}).encode() + b'\n')
    responder = threading.Thread(target=answer_start)
    responder.start()
    try:
        eventually(lambda: observer.live_state()['nodes'].get('silent', {}).get('online'))
        run = observer.start_run()
        responder.join(timeout=1)
        ending = threading.Thread(target=lambda: observer.end_run(run, timeout=.4))
        ending.start()
        eventually(lambda: observer.live_state()['phase'] == 'ending')
        with pytest.raises(RuntimeError, match='active or starting'):
            observer.start_run()
        ending.join(timeout=2)
        assert not ending.is_alive()
        assert observer.store.participants(run)[0]['termination'] == 'timed_out'
    finally:
        sock.close()
        observer.close()


def test_replacement_keeps_live_node_and_records_old_instance_offline(tmp_path):
    from observer import ObserverService

    observer = ObserverService(db_path=tmp_path / 'runs.sqlite', port=0, http_port=0)
    observer.start()
    old = socket.create_connection(observer.address, timeout=1)
    new = socket.create_connection(observer.address, timeout=1)
    def register(sock, instance):
        sock.sendall(json.dumps({'type': 'register', 'node_id': 'same', 'instance_id': instance,
                                 'health': 'healthy', 'peers': []}).encode() + b'\n')
    try:
        register(old, 'old-instance')
        eventually(lambda: observer.live_state()['nodes'].get('same', {}).get('online'))
        run = observer.store.start({'same': {'online': True, 'peers': []}}, [('same', 'old-instance')])
        observer.store.end(run)
        with observer._condition:
            observer._mark_offline('same', 'old-instance')  # Heartbeat expiry before socket cleanup.
        assert [event for event in observer.store.timeline(run)['events'] if event['kind'] == 'offline'] == []
        register(new, 'replacement')
        eventually(lambda: observer._nodes.get('same', {}).get('instance_id') == 'replacement')
        eventually(lambda: observer.store.shutdown_states(run)[0]['connection_closed'])
        assert len([event for event in observer.store.timeline(run)['events']
                    if event['kind'] == 'offline']) == 1
        assert observer.live_state()['nodes']['same']['online']
    finally:
        old.close()
        new.close()
        observer.close()
