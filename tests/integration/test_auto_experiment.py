"""Opt-in loopback tests: the observer runs a whole experiment with no person."""
import json
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.local_integration
ROOT = Path(__file__).resolve().parents[2]


def free_ports(count):
    sockets = [socket.socket() for _ in range(count)]
    try:
        for sock in sockets:
            sock.bind(('127.0.0.1', 0))
        return [sock.getsockname()[1] for sock in sockets]
    finally:
        for sock in sockets:
            sock.close()


def eventually(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(.02)
    raise AssertionError('condition did not become true')


@pytest.fixture
def lab(tmp_path):
    """An observer plus a way to start linked loopback nodes; all closed afterwards."""
    import infections
    from node import Node
    from observer import ObserverService

    observer = ObserverService(db_path=tmp_path / 'runs.sqlite', port=0, http_port=0,
                               preflight_quiet_seconds=.05)
    observer.start()
    nodes = {}

    class Lab:
        def __init__(self):
            self.observer = observer
            self.nodes = nodes

        def plan(self, names, links):
            self.ports = dict(zip(names, free_ports(len(names))))
            self.links = links

        def start(self, name, *, infection='flood', initially_infected=False,
                  background_interval=None):
            linked = [b if a == name else a for a, b in self.links if name in (a, b)]
            node = Node(name, port=self.ports[name], observer=observer.address,
                        peers=[('127.0.0.1', self.ports[other]) for other in linked],
                        allowed_node_ids=linked, infection=infections.load(infection),
                        initially_infected=initially_infected,
                        background_interval=background_interval)
            node._peer_interval = .05
            nodes[name] = node
            node.start()
            return node

    try:
        yield Lab()
    finally:
        for node in nodes.values():
            node.close()
        observer.close()


def events(observer, run_id, kind):
    return [e for e in observer.store.timeline(run_id)['events'] if e['kind'] == kind]


def test_flood_reaches_every_node_and_unlinked_nodes_never_connect(lab):
    links = [('a', 'b'), ('b', 'c')]
    lab.plan('abc', links)
    lab.start('a', initially_infected=True)
    lab.start('b')
    lab.start('c')

    run_id, reason = lab.observer.run_unattended('abc', links=links, join_timeout=5,
                                                 duration=10, settle=.3, topology='chain')

    assert reason == 'all_infected'
    assert [run['topology'] for run in lab.observer.store.runs()] == ['chain']
    frame = lab.observer.store.frame(run_id)
    assert {name: frame[name]['health'] for name in 'abc'} == dict.fromkeys('abc', 'infected')
    assert [e['data'] for e in events(lab.observer, run_id, 'ended')] == [{'reason': 'all_infected'}]
    assert lab.observer.store.run_metadata(run_id)['status'] == 'completed'
    # a and c have no link: neither ever reports the other as a peer.
    timeline = lab.observer.store.timeline(run_id)
    states = [timeline['initial']] + [{e['node_id']: e['data']} for e in timeline['events']
                                      if e['kind'] in ('state', 'join', 'online')]
    for snapshot in states:
        assert 'c' not in snapshot.get('a', {}).get('peers', [])
        assert 'a' not in snapshot.get('c', {}).get('peers', [])
    # The spread itself was recorded, not lost before the run existed.
    infections_sent = [e for e in events(lab.observer, run_id, 'activity')
                       if e['data'].get('kind') == 'infection' and e['data'].get('event') == 'sent']
    assert {e['node_id'] for e in infections_sent} >= {'a', 'b'}
    # Replay order is causal: every infector is saved as infected before its victim.
    infected_at, infected_by = {}, {}
    for event in timeline['events']:
        if event['kind'] == 'state' and event['data']['health'] == 'infected':
            infected_at.setdefault(event['node_id'], event['id'])
            infected_by.setdefault(event['node_id'], event['data'].get('infected_by'))
    assert infected_by == {'a': None, 'b': 'a', 'c': 'b'}
    assert infected_at['a'] < infected_at['b'] < infected_at['c']
    eventually(lambda: all(node.stop_requested.is_set() for node in lab.nodes.values()))


def test_background_messages_are_saved_and_never_change_health(lab):
    links = [('a', 'b'), ('b', 'c')]
    lab.plan('abc', links)
    for name in 'abc':
        lab.start(name, infection='none', background_interval=(.05, .1))

    run_id, reason = lab.observer.run_unattended('abc', links=links, join_timeout=5,
                                                 duration=1.5, settle=.3)

    assert reason == 'duration'
    background = [e for e in events(lab.observer, run_id, 'activity')
                  if e['data'].get('kind') == 'background']
    sent = [e for e in background if e['data']['event'] == 'sent']
    received = [e for e in background if e['data']['event'] == 'received']
    assert sent and received
    linked = {frozenset(link) for link in links}
    for event in background:
        assert frozenset((event['node_id'], event['data']['peer_id'])) in linked
        assert event['data']['text']
    frame = lab.observer.store.frame(run_id)
    assert {name: frame[name]['health'] for name in 'abc'} == dict.fromkeys('abc', 'healthy')


def test_experiment_starts_only_when_every_expected_node_is_present(lab):
    lab.plan('ab', [('a', 'b')])
    lab.start('a', initially_infected=True)
    result = {}
    runner = threading.Thread(target=lambda: result.update(zip(
        ('run', 'reason'), lab.observer.run_unattended(
            'ab', links=[('a', 'b')], join_timeout=5, duration=10, settle=.1))))
    runner.start()
    time.sleep(.4)
    assert lab.observer.store.runs() == [] and lab.nodes['a'].health == 'healthy'
    lab.start('b')
    runner.join(timeout=8)
    assert result['reason'] == 'all_infected'


def test_missing_node_aborts_without_recording_an_experiment(lab):
    from observer import ExperimentAborted
    lab.plan('ab', [])
    lab.start('a', initially_infected=True)
    with pytest.raises(ExperimentAborted, match='node b'):
        lab.observer.run_unattended('ab', join_timeout=.4, duration=5)
    assert lab.observer.store.runs() == []
    assert lab.nodes['a'].health == 'healthy'


def test_missing_link_aborts_without_recording_an_experiment(lab):
    from observer import ExperimentAborted
    lab.plan('ab', [])  # both nodes run, but nothing links them
    lab.start('a')
    lab.start('b')
    with pytest.raises(ExperimentAborted, match='link a-b'):
        lab.observer.run_unattended('ab', links=[('a', 'b')], join_timeout=.4, duration=5)
    assert lab.observer.store.runs() == []


def test_experiment_ends_at_its_duration_when_not_everyone_is_infected(lab):
    lab.plan('ab', [('a', 'b')])
    lab.start('a', infection='none', initially_infected=True)
    lab.start('b', infection='none')
    started = time.monotonic()
    run_id, reason = lab.observer.run_unattended('ab', links=[('a', 'b')], join_timeout=5,
                                                 duration=.6)
    assert reason == 'duration'
    assert time.monotonic() - started >= .6
    assert events(lab.observer, run_id, 'ended')[0]['data'] == {'reason': 'duration'}
    frame = lab.observer.store.frame(run_id)
    assert (frame['a']['health'], frame['b']['health']) == ('infected', 'healthy')


def test_cli_exits_nonzero_when_expected_nodes_never_join(tmp_path):
    result = subprocess.run(
        [sys.executable, str(ROOT / 'observer.py'), '--db', str(tmp_path / 'runs.sqlite'),
         '--report-port', '0', '--http-port', '0', '--no-open-ui', '--auto',
         '--expect-node', 'ghost', '--join-timeout', '0.5'],
        capture_output=True, text=True, timeout=20, cwd=ROOT)
    assert result.returncode == 3, result.stderr
    assert 'ghost' in result.stderr


def test_whole_experiment_as_separate_processes(tmp_path):
    """The real command lines: one observer process and three node processes."""
    import sqlite3
    db = tmp_path / 'runs.sqlite'
    report, http, a, b, c = free_ports(5)
    ports = {'a': a, 'b': b, 'c': c}
    linked = {'a': ['b'], 'b': ['a', 'c'], 'c': ['b']}
    observer = subprocess.Popen(
        [sys.executable, str(ROOT / 'observer.py'), '--db', str(db), '--report-port', str(report),
         '--http-port', str(http), '--no-open-ui', '--auto', '--join-timeout', '20',
         '--duration', '20', '--expect-node', 'a', '--expect-node', 'b', '--expect-node', 'c',
         '--expect-link', 'a:b', '--expect-link', 'b:c'],
        cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    nodes = []
    try:
        for name in 'abc':
            argv = [sys.executable, str(ROOT / 'node.py'), '--node-id', name,
                    '--listen-port', str(ports[name]), '--observer', f'127.0.0.1:{report}',
                    '--infection', 'flood']
            for other in linked[name]:
                argv += ['--peer', f'127.0.0.1:{ports[other]}', '--allow-node-id', other]
            if name == 'a':
                argv.append('--initially-infected')
            nodes.append(subprocess.Popen(argv, cwd=ROOT, stderr=subprocess.DEVNULL))
        out, err = observer.communicate(timeout=60)
        assert observer.returncode == 0, err
        assert 'all_infected' in out
        for node in nodes:
            assert node.wait(timeout=10) == 0, 'a node exits by itself when the experiment ends'
    finally:
        for process in (observer, *nodes):
            if process.poll() is None:
                process.kill()
    with sqlite3.connect(db) as connection:
        assert connection.execute('SELECT status FROM runs').fetchall() == [('completed',)]
        reasons = connection.execute("SELECT data FROM events WHERE kind='ended'").fetchall()
    assert [json.loads(row[0]) for row in reasons] == [{'reason': 'all_infected'}]
