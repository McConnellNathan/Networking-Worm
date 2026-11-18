"""Saved runs reconstruct graph frames independently of live observer state."""


def test_saved_run_reloads_and_replays_in_order(tmp_path):
    from observer import ExperimentStore

    path = tmp_path / 'runs.sqlite'
    store = ExperimentStore(path)
    initial = {'a': {'health': 'healthy', 'peers': ['b'], 'online': True}}
    run = store.start(initial, [('a', 'instance-a')])
    store.record(run, 'state', 'a', {'health': 'infected', 'peers': ['b'], 'online': True}, at=100.0)
    store.record(run, 'offline', 'a', {}, at=101.0)
    store.end(run, at=102.0)
    store.close()

    reopened = ExperimentStore(path)
    try:
        timeline = reopened.timeline(run)
        assert timeline['initial']['a']['health'] == 'healthy'
        assert reopened.frame(run, before_event=0)['a']['health'] == 'healthy'
        assert reopened.frame(run, before_event=1)['a']['health'] == 'infected'
        assert reopened.frame(run, before_event=2)['a']['online'] is False
        assert reopened.runs()[0]['id'] == run
    finally:
        reopened.close()


def test_only_one_active_run_and_participant_status_persists(tmp_path):
    import pytest
    from observer import ExperimentStore

    store = ExperimentStore(tmp_path / 'runs.sqlite')
    try:
        run = store.start({}, [('a', 'instance-a')])
        with pytest.raises(RuntimeError, match='active'):
            store.start({}, [])
        store.termination(run, 'instance-a', 'acknowledged')
        store.end(run)
        assert store.participants(run) == [{'node_id': 'a', 'instance_id': 'instance-a', 'termination': 'acknowledged'}]
        assert store.start({}, []) != run
    finally:
        store.close()


def test_interrupted_run_persists_across_restart(tmp_path):
    from observer import ExperimentStore

    path = tmp_path / 'runs.sqlite'
    store = ExperimentStore(path)
    run = store.start({'a': {'health': 'healthy', 'peers': [], 'online': True}}, [('a', 'instance-a')])
    store.close()  # crash-style shutdown: no end() call

    reopened = ExperimentStore(path)
    try:
        saved = reopened.timeline(run)
        assert saved['status'] == 'interrupted'
        assert saved['ended'] is not None
        assert reopened.participant_run('instance-a') == run
    finally:
        reopened.close()


def test_termination_distinguishes_acknowledgement_from_connection_close(tmp_path):
    from observer import ExperimentStore

    store = ExperimentStore(tmp_path / 'runs.sqlite')
    try:
        run = store.start({}, [('a', 'instance-a')])
        store.end(run)
        store.termination(run, 'instance-a', 'sent')
        store.termination(run, 'instance-a', 'acknowledged')
        store.connection_closed(run, 'instance-a')
        state = store.shutdown_states(run)[0]
        assert state['command_sent'] is True
        assert state['command_acknowledged'] is True
        assert state['connection_closed'] is True
        assert state['process_exit_confirmed'] is False
    finally:
        store.close()


def test_replay_handles_late_join_and_equal_timestamp_order(tmp_path):
    from observer import ExperimentStore

    store = ExperimentStore(tmp_path / 'runs.sqlite')
    try:
        run = store.start({}, [])
        node = {'health': 'healthy', 'peers': [], 'online': True}
        store.record(run, 'join', 'late', node, at=100)
        store.record(run, 'state', 'late', {**node, 'health': 'infected'}, at=100)
        store.record(run, 'offline', 'late', {}, at=100)
        store.end(run)
        assert store.frame(run, before_event=0) == {}
        assert store.frame(run, before_event=1)['late']['health'] == 'healthy'
        assert store.frame(run, before_event=2)['late']['health'] == 'infected'
        assert store.frame(run, before_event=3)['late']['online'] is False
    finally:
        store.close()


def test_old_database_gains_an_empty_topology_and_new_runs_record_theirs(tmp_path):
    import sqlite3
    from observer import ExperimentStore

    path = tmp_path / 'old.sqlite'
    with sqlite3.connect(path) as old:
        old.execute('CREATE TABLE runs (id TEXT PRIMARY KEY, started REAL NOT NULL, '
                    'ended REAL, initial TEXT NOT NULL, status TEXT NOT NULL DEFAULT "active")')
        old.execute("INSERT INTO runs VALUES ('old-run', 1.0, 2.0, '{}', 'completed')")
    old.close()

    store = ExperimentStore(path)
    try:
        run = store.start({}, [], topology='flat')
        store.end(run)
        listed = {entry['id']: entry for entry in store.runs()}
        assert listed['old-run']['topology'] is None
        assert listed[run]['topology'] == 'flat'
        # Names are given on the host after the merge; a run database has none.
        assert listed[run]['name'] is None
    finally:
        store.close()
