"""Opt-in local socket tests for reporting and experiment control."""
import json
import time
from urllib.request import Request, urlopen

import pytest

pytestmark = pytest.mark.local_integration


def eventually(predicate, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(.02)
    raise AssertionError('condition did not become true')


def test_observer_tracks_infection_and_ends_only_run_participants(tmp_path):
    from node import Node
    from observer import ObserverService

    observer = ObserverService(db_path=tmp_path / 'runs.sqlite', port=0, http_port=0, heartbeat_timeout=1)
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
        outsider.start()
        eventually(lambda: 'outsider' in observer.live_state()['nodes'])
        source.send_infection('target')
        eventually(lambda: observer.live_state()['nodes']['target']['health'] == 'infected')
        result = observer.end_run(run, timeout=1)
        assert result['participants']['source'] == 'acknowledged'
        assert result['participants']['target'] == 'acknowledged'
        assert outsider.stop_requested.is_set() is False
        assert target.stop_requested.is_set()
        assert source.stop_requested.is_set()
        assert observer.store.frame(run)['target']['health'] == 'infected'
    finally:
        outsider.close()
        if source is not None:
            source.close()
        target.close()
        observer.close()


def test_http_lists_saved_runs_and_replay_after_restart(tmp_path):
    from observer import ObserverService

    db = tmp_path / 'runs.sqlite'
    observer = ObserverService(db_path=db, port=0, http_port=0)
    observer.start()
    run = observer.start_run()
    observer.end_run(run, timeout=.1)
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
        assert timeline['ended'] is not None
        with urlopen(base + '/', timeout=2) as response:
            assert b'Experiments' in response.read()
    finally:
        reopened.close()
