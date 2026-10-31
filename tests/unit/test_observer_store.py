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
