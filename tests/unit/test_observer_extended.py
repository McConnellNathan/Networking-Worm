"""Observer HTTP API, activity, and reporter regressions."""
import json
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest


def test_control_token_and_shutdown_response(tmp_path):
    from observer import ObserverService

    service = ObserverService(db_path=tmp_path / 'runs.sqlite', port=0, http_port=0)
    service.start()
    base = f'http://127.0.0.1:{service.http_address[1]}'
    try:
        with pytest.raises(HTTPError) as denied:
            urlopen(Request(base + '/api/shutdown', method='POST'), timeout=2)
        assert denied.value.code == 403
        with urlopen(Request(base + '/api/shutdown', method='POST',
                             headers={'X-Observer-Token': service.control_token}), timeout=3) as response:
            assert json.load(response)['reachable'] == []
        assert service.shutdown_requested.wait(2)
    finally:
        service.close()


def test_activity_is_saved_only_for_the_active_experiment(tmp_path):
    from observer import ObserverService

    service = ObserverService(db_path=tmp_path / 'runs.sqlite', port=0, http_port=0)
    try:
        run = service.store.start({}, [('a', 'instance-a')])
        service._add_activity('a', 'instance-a', run, {'event': 'sent', 'request_id': 'early'})
        service._active_run = run
        service._add_activity('a', 'instance-a', None, {'event': 'sent', 'request_id': 'no-run'})
        service._add_activity('b', 'instance-b', run, {'event': 'sent', 'request_id': 'outsider'})
        service._add_activity('a', 'instance-a', run, {'event': 'sent', 'request_id': 'saved'})
        saved = service.store.events_page(run)['events']
        assert [event['data']['request_id'] for event in saved] == ['saved']
    finally:
        service.close()


def test_reporter_queue_discards_oldest_and_reports_loss():
    from collections import deque
    from protocol.observer_client import ObserverReporter

    class Node:
        node_id = 'a'
        health = 'healthy'

        def connected_peer_ids(self):
            return []

    reporter = ObserverReporter(Node(), ('127.0.0.1', 7000))
    reporter._activity = deque(maxlen=2)
    reporter.activity({'event': 'sent', 'request_id': 'old'})
    reporter.activity({'event': 'sent', 'request_id': 'keep-1'})
    reporter.activity({'event': 'sent', 'request_id': 'keep-2'})
    sent = []
    reporter._send = lambda _sock, value: sent.append(value)
    reporter._flush_activity(None)
    assert sent[0]['data'] == {'event': 'lost', 'count': 1}
    assert [entry['data']['request_id'] for entry in sent[1:]] == ['keep-1', 'keep-2']


def test_reporter_flush_yields_after_four_reports_and_keeps_failed_entry():
    from protocol.observer_client import ObserverReporter

    class Node:
        node_id = 'a'
        health = 'healthy'
        stop_requested = threading.Event()

        def connected_peer_ids(self):
            return []

        def request_stop(self):
            self.stop_requested.set()

    node = Node()
    reporter = ObserverReporter(node, ('127.0.0.1', 7000))
    for number in range(6):
        reporter.activity({'event': 'sent', 'request_id': str(number)})
    sent = []
    reporter._send = lambda _sock, value: sent.append(value)
    reporter._flush_activity(None)
    assert len(sent) == 4
    assert len(reporter._activity) == 2
    assert reporter._handle_command(None, {'type': 'shutdown', 'run_id': 'run'})
    assert node.stop_requested.is_set()

    reporter._send = lambda _sock, _value: (_ for _ in ()).throw(OSError('unavailable'))
    with pytest.raises(OSError):
        reporter._flush_activity(None)
    assert [entry['data']['request_id'] for entry in reporter._activity] == ['4', '5']


def test_reporter_loss_keeps_each_evicted_run_and_concurrent_losses():
    from collections import deque
    from protocol.observer_client import ObserverReporter

    class Node:
        node_id = 'a'
        health = 'healthy'

        def connected_peer_ids(self):
            return []

    reporter = ObserverReporter(Node(), ('127.0.0.1', 7000))
    reporter._activity = deque(maxlen=2)
    reporter.run_id = 'old'
    reporter.activity({'event': 'sent', 'request_id': 'old-1'})
    reporter.activity({'event': 'sent', 'request_id': 'old-2'})
    reporter.run_id = 'new'
    reporter.activity({'event': 'sent', 'request_id': 'new-1'})
    reporter.activity({'event': 'sent', 'request_id': 'new-2'})
    sent = []

    def send(_sock, value):
        sent.append(value)
        if value['data'].get('event') == 'lost' and value['run_id'] == 'old':
            reporter.activity({'event': 'sent', 'request_id': 'new-3'})

    reporter._send = send
    reporter._flush_activity(None)
    reporter._flush_activity(None)
    losses = [(entry['run_id'], entry['data']['count']) for entry in sent
              if entry['data']['event'] == 'lost']
    assert losses == [('old', 2), ('new', 1)]


def test_reporter_does_not_count_an_inflight_success_as_lost():
    from collections import deque
    from protocol.observer_client import ObserverReporter

    class Node:
        node_id = 'a'
        health = 'healthy'

        def connected_peer_ids(self):
            return []

    reporter = ObserverReporter(Node(), ('127.0.0.1', 7000))
    reporter._activity = deque(maxlen=1)
    reporter.run_id = 'run'
    reporter.activity({'event': 'sent', 'request_id': 'first'})
    sent = []

    def send(_sock, value):
        sent.append(value)
        if value['data'].get('request_id') == 'first':
            reporter.activity({'event': 'sent', 'request_id': 'second'})

    reporter._send = send
    reporter._flush_activity(None)
    assert [entry['data'].get('request_id') for entry in sent] == ['first', 'second']
    assert not reporter._activity_lost


def test_offline_node_does_not_record_before_connection_closes(tmp_path):
    from observer import ObserverService

    service = ObserverService(db_path=tmp_path / 'runs.sqlite', port=0, http_port=0)
    try:
        old = service.store.start({'a': {'online': True, 'peers': []}}, [('a', 'old-instance')])
        service.store.end(old)
        new = service.store.start({'b': {'online': True, 'peers': []}}, [('b', 'new-instance')])
        service._active_run = new
        service._nodes['a'] = {'instance_id': 'old-instance', 'online': True,
                               'health': 'healthy', 'peers': [], 'last_seen': 0}
        service._mark_offline('a', 'old-instance')
        assert service.store.timeline(old)['events'] == []
        assert service.store.timeline(new)['events'] == []
        service._nodes['a'] = {'instance_id': 'replacement', 'online': True,
                               'health': 'healthy', 'peers': [], 'last_seen': 0}
        service._mark_offline('a', 'old-instance')
        assert service._nodes['a']['online']
    finally:
        service.close()


def test_offline_live_node_is_removed_after_grace_period(tmp_path):
    from observer import ObserverService

    service = ObserverService(db_path=tmp_path / 'runs.sqlite', port=0, http_port=0)
    service.start()
    try:
        with service._condition:
            service._nodes['a'] = {'instance_id': 'old-instance', 'online': False,
                                   'health': 'healthy', 'peers': [], 'last_seen': 0,
                                   'offline_since': time.monotonic() - 3}
        def present():
            with service._condition:
                return 'a' in service._nodes
        deadline = time.monotonic() + 1
        while present() and time.monotonic() < deadline:
            time.sleep(.02)
        assert not present()
    finally:
        service.close()


def test_cli_auto_mode_arguments():
    import pytest
    from observer import parse_args
    args = parse_args(['--auto', '--host', '0.0.0.0', '--expect-node', 'a', '--expect-node', 'b',
                       '--expect-link', 'a:b', '--join-timeout', '30', '--duration', '5'])
    assert args.auto and args.host == '0.0.0.0'
    assert args.expect_node == ['a', 'b'] and args.expect_link == [('a', 'b')]
    assert (args.join_timeout, args.duration) == (30, 5)
    assert args.topology is None
    assert parse_args(['--auto', '--expect-node', 'a', '--topology', 'ring']).topology == 'ring'
    for bad in (['--auto'],                                        # nothing to wait for
                ['--auto', '--expect-node', 'a', '--expect-link', 'a:zzz'],
                ['--auto', '--expect-node', 'a', '--duration', '0'],
                ['--host', '8.8.8.8'], ['--host', 'example.com']):
        with pytest.raises(SystemExit):
            parse_args(bad)


def test_http_control_api_stays_on_loopback_when_reports_listen_on_all_networks(tmp_path):
    """Nodes reach the report port across networks; the UI and its controls stay local."""
    from observer import ObserverService
    from protocol.validation import allow_addresses
    allow_addresses(['0.0.0.0'])
    observer = ObserverService(db_path=tmp_path / 'runs.sqlite', host='0.0.0.0', port=0, http_port=0)
    try:
        assert observer.address[0] == '0.0.0.0'
        assert observer.http_address[0] == '127.0.0.1'
    finally:
        observer.store.close()


def test_live_control_and_live_view_routes_are_gone(tmp_path):
    """Experiments only run unattended; the HTTP API is replay plus Exit."""
    from observer import ObserverService

    service = ObserverService(db_path=tmp_path / 'runs.sqlite', port=0, http_port=0)
    service.start()
    base = f'http://127.0.0.1:{service.http_address[1]}'
    token = {'X-Observer-Token': service.control_token}
    try:
        for method, path in (('GET', '/api/state'), ('GET', '/api/activity'),
                             ('POST', '/api/experiments'), ('POST', '/api/experiments/abc/end')):
            with pytest.raises(HTTPError) as missing:
                urlopen(Request(base + path, method=method, headers=token), timeout=2)
            assert missing.value.code == 404, (method, path)
        assert service.store.runs() == []
    finally:
        service.close()


def test_saved_experiment_list_and_replay_routes_still_serve(tmp_path):
    from observer import ObserverService

    service = ObserverService(db_path=tmp_path / 'runs.sqlite', port=0, http_port=0)
    run = service.store.start({'a': {'online': True, 'health': 'healthy', 'peers': []}},
                              [('a', 'instance-a')])
    service.store.record(run, 'state', 'a', {'online': True, 'health': 'infected', 'peers': []})
    service.store.end(run)
    service.start()
    base = f'http://127.0.0.1:{service.http_address[1]}/api/experiments'
    def get(path):
        with urlopen(base + path, timeout=2) as response:
            return json.load(response)
    try:
        assert [item['id'] for item in get('')] == [run]
        assert get(f'/{run}')['status'] == 'completed'
        assert get(f'/{run}/meta')['event_count'] == 1
        assert get(f'/{run}/events?after=0&limit=10')['events'][0]['kind'] == 'state'
        assert get(f'/{run}/frame?before=1')['a']['health'] == 'infected'
    finally:
        service.close()


# --- Deleting an experiment through the replay API ------------------------------------


@pytest.fixture
def library_replay(tmp_path):
    """A replay over experiments/library.sqlite holding run-1 and run-2, each with a raw copy."""
    import sqlite3

    from containment.host import results
    from observer import ObserverService
    from tests.test_results import make_run_db

    experiments = tmp_path / 'experiments'
    library = experiments / 'library.sqlite'
    for stamp, run_id in (('20261118-100000', 'run-1'), ('20261118-110000', 'run-2')):
        folder = experiments / 'runs' / stamp
        folder.mkdir(parents=True)
        results.merge_into_library(make_run_db(folder / 'experiments.sqlite', run_id), library)
    service = ObserverService(db_path=library, port=0, http_port=0, output_root=tmp_path / 'output')
    service.start()

    class Replay:
        base = f'http://127.0.0.1:{service.http_address[1]}'

        def __init__(self):
            self.service, self.experiments = service, experiments

        def delete(self, run_id, *, token=True):
            headers = {'X-Observer-Token': service.control_token} if token else {}
            request = Request(f'{self.base}/api/experiments/{run_id}/delete', method='POST',
                              headers=headers)
            try:
                with urlopen(request, timeout=2) as response:
                    return response.status, json.load(response)
            except HTTPError as error:
                return error.code, json.load(error)

        def rows(self, run_id):
            with sqlite3.connect(library) as db:
                return [db.execute(f'SELECT count(*) FROM {table} WHERE {key}=?', (run_id,)).fetchone()[0]
                        for table, key in (('runs', 'id'), ('participants', 'run_id'),
                                           ('events', 'run_id'), ('experiment_names', 'run_id'))]

    try:
        yield Replay()
    finally:
        service.close()


def test_delete_without_the_token_is_forbidden(library_replay):
    assert library_replay.delete('run-1', token=False)[0] == 403
    assert library_replay.rows('run-1') == [1, 1, 4, 1]


def test_deleting_an_unknown_experiment_is_not_found(library_replay):
    assert library_replay.delete('nope') == (404, {'error': 'experiment not found'})


def test_the_active_or_ending_experiment_cannot_be_deleted(library_replay):
    library_replay.service._active_run = 'run-1'
    status, body = library_replay.delete('run-1')
    assert status == 409 and 'still running' in body['error']
    library_replay.service._active_run = None
    library_replay.service._ending_run = 'run-1'
    assert library_replay.delete('run-1')[0] == 409
    assert library_replay.rows('run-1') == [1, 1, 4, 1]
    library_replay.service._ending_run = None


def test_a_delete_removes_the_rows_and_raw_copy_and_reports_them(library_replay):
    status, body = library_replay.delete('run-1')
    assert status == 200
    assert body == {'id': 'run-1', 'raw_copies': {'removed': ['20261118-100000'],
                                                  'kept': ['20261118-110000']}}
    assert library_replay.rows('run-1') == [0, 0, 0, 0]
    assert library_replay.rows('run-2') == [1, 1, 4, 1]
    assert not (library_replay.experiments / 'runs' / '20261118-100000').exists()
    with urlopen(library_replay.base + '/api/experiments', timeout=2) as response:
        assert [run['id'] for run in json.load(response)] == ['run-2']


def test_the_experiments_folder_defaults_to_the_librarys_parent(tmp_path):
    from observer import ObserverService

    service = ObserverService(db_path=tmp_path / 'lib' / 'library.sqlite', port=0, http_port=0)
    try:
        assert service.experiments_dir == tmp_path / 'lib'
    finally:
        service.close()


@pytest.mark.parametrize('extra', [{'seq': -1}, {'seq': 'x'}, {'seq': True},
                                   {'infected_by': ''}, {'infected_by': 5}])
def test_observer_rejects_malformed_sequence_or_infector(tmp_path, extra):
    from observer import _report_state

    with pytest.raises(ValueError):
        _report_state({'type': 'state', 'node_id': 'a', 'instance_id': 'i1',
                       'health': 'infected', 'peers': [], **extra})
