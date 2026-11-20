"""Results leave the VM read-only and are merged into one library; nothing is overwritten."""
import sqlite3
import subprocess
from pathlib import Path

import pytest

from containment.host import results


def make_run_db(path, run_id, *, events=3, status="completed", topology="flat"):
    """Write a database exactly as the observer does, holding one experiment."""
    from observer import ExperimentStore
    store = ExperimentStore(path)
    store.start({"a": {"health": "healthy", "peers": [], "online": True}},
                [("a", f"inst-{run_id}")], run_id=run_id, topology=topology)
    for index in range(events):
        store.record(run_id, "state", "a", {"health": "infected", "n": index})
    store.record(run_id, "ended", None, {"reason": "all_infected"})
    if status == "completed":
        store.end(run_id)
    store.close()
    return path


def rows(db, query):
    with sqlite3.connect(db) as connection:
        return connection.execute(query).fetchall()


def test_merging_twice_adds_nothing_the_second_time(tmp_path):
    run_db = make_run_db(tmp_path / "run.sqlite", "run-1")
    library = tmp_path / "experiments" / "library.sqlite"
    assert results.merge_into_library(run_db, library) == ["run-1"]
    assert results.merge_into_library(run_db, library) == []
    assert rows(library, "SELECT id,status FROM runs") == [("run-1", "completed")]
    assert rows(library, "SELECT count(*) FROM events")[0][0] == 4
    assert rows(library, "SELECT count(*) FROM participants")[0][0] == 1


def test_two_different_experiments_both_survive_with_events_in_order(tmp_path):
    library = tmp_path / "library.sqlite"
    results.merge_into_library(make_run_db(tmp_path / "one.sqlite", "run-1", events=2), library)
    results.merge_into_library(make_run_db(tmp_path / "two.sqlite", "run-2", events=5), library)
    assert sorted(r[0] for r in rows(library, "SELECT id FROM runs")) == ["run-1", "run-2"]
    # Both source databases number their events from 1; the library must keep both sets.
    assert rows(library, "SELECT run_id,count(*) FROM events GROUP BY run_id ORDER BY run_id") == [
        ("run-1", 3), ("run-2", 6)]
    order = [r[0] for r in rows(library, "SELECT data FROM events WHERE run_id='run-2' ORDER BY id")]
    assert order[-1] == '{"reason":"all_infected"}' and '"n":0' in order[0]


def test_merge_never_changes_an_experiment_already_in_the_library(tmp_path):
    library = tmp_path / "library.sqlite"
    results.merge_into_library(make_run_db(tmp_path / "one.sqlite", "run-1", events=2), library)
    before = rows(library, "SELECT * FROM events ORDER BY id")
    changed = make_run_db(tmp_path / "changed.sqlite", "run-1", events=9)
    assert results.merge_into_library(changed, library) == []
    assert rows(library, "SELECT * FROM events ORDER BY id") == before


def test_merge_leaves_the_copied_database_untouched_and_rejects_non_databases(tmp_path):
    run_db = make_run_db(tmp_path / "run.sqlite", "run-1", status="active")
    original = run_db.read_bytes()
    results.merge_into_library(run_db, tmp_path / "library.sqlite")
    assert run_db.read_bytes() == original
    junk = tmp_path / "junk.sqlite"
    junk.write_text("this is not a database")
    with pytest.raises(results.ResultsError):
        results.merge_into_library(junk, tmp_path / "library.sqlite")
    with pytest.raises(results.ResultsError):
        results.merge_into_library(tmp_path / "missing.sqlite", tmp_path / "library.sqlite")


def test_merged_library_replays_through_the_observer_store(tmp_path):
    from observer import ExperimentStore
    library = tmp_path / "library.sqlite"
    results.merge_into_library(make_run_db(tmp_path / "one.sqlite", "run-1"), library)
    results.merge_into_library(make_run_db(tmp_path / "two.sqlite", "run-2"), library)
    store = ExperimentStore(library)
    try:
        assert {run["id"] for run in store.runs()} == {"run-1", "run-2"}
        assert store.frame("run-2")["a"]["health"] == "infected"
        assert store.timeline("run-1")["events"][-1]["data"] == {"reason": "all_infected"}
    finally:
        store.close()


def make_old_run_db(path, run_id, started=1_700_000_000.0):
    """A run database written before runs recorded their topology."""
    with sqlite3.connect(path) as old:
        old.execute("CREATE TABLE runs (id TEXT PRIMARY KEY, started REAL NOT NULL, "
                    'ended REAL, initial TEXT NOT NULL, status TEXT NOT NULL DEFAULT "active")')
        old.execute("CREATE TABLE participants (run_id TEXT NOT NULL, node_id TEXT NOT NULL, "
                    'instance_id TEXT NOT NULL, termination TEXT NOT NULL DEFAULT "pending", '
                    "command_sent INTEGER NOT NULL DEFAULT 0, acknowledged INTEGER NOT NULL DEFAULT 0, "
                    "connection_closed INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(run_id,instance_id))")
        old.execute("CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, "
                    "at REAL NOT NULL, kind TEXT NOT NULL, node_id TEXT, data TEXT NOT NULL)")
        old.execute("INSERT INTO runs VALUES (?,?,?,'{}','completed')", (run_id, started, started + 5))
        old.execute("INSERT INTO events(run_id,at,kind,node_id,data) VALUES (?,?,'ended',NULL,'{}')",
                    (run_id, started + 5))
    old.close()
    return path


def test_merge_carries_the_topology_of_each_run(tmp_path):
    library = tmp_path / "library.sqlite"
    results.merge_into_library(make_run_db(tmp_path / "one.sqlite", "run-1", topology="ring"), library)
    assert rows(library, "SELECT id,topology FROM runs") == [("run-1", "ring")]


@pytest.mark.parametrize("old_first", [True, False])
def test_old_run_database_without_topology_still_merges(tmp_path, old_first):
    library = tmp_path / "library.sqlite"
    merges = [(make_old_run_db(tmp_path / "old.sqlite", "old-run"), ["old-run"]),
              (make_run_db(tmp_path / "new.sqlite", "new-run", topology="star"), ["new-run"])]
    for run_db, added in (merges if old_first else merges[::-1]):
        assert results.merge_into_library(run_db, library) == added
    assert sorted(rows(library, "SELECT id,topology FROM runs")) == [
        ("new-run", "star"), ("old-run", None)]


@pytest.fixture
def utc(monkeypatch):
    """Default names use local time; pin it so expected names are literals."""
    import time
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def started_at(run_db, started):
    with sqlite3.connect(run_db) as connection:
        connection.execute("UPDATE runs SET started=?", (started,))
    connection.close()
    return run_db


def listed_names(library):
    from observer import ExperimentStore
    store = ExperimentStore(library)
    try:
        return {run["id"]: run["name"] for run in store.runs()}
    finally:
        store.close()


def test_merge_names_each_new_run_after_its_topology_and_local_start_time(tmp_path, utc):
    library = tmp_path / "library.sqlite"
    run_db = started_at(make_run_db(tmp_path / "one.sqlite", "run-1", topology="ring"), 1_700_000_000.0)
    results.merge_into_library(run_db, library)
    results.merge_into_library(make_old_run_db(tmp_path / "old.sqlite", "old-run", 1_700_000_060.0), library)
    assert listed_names(library) == {"run-1": "ring 2023-11-14 22:13:20",
                                     "old-run": "unknown 2023-11-14 22:14:20"}


def test_same_default_name_gets_a_numbered_suffix(tmp_path, utc):
    library = tmp_path / "library.sqlite"
    for run_id in ("run-1", "run-2", "run-3"):
        run_db = started_at(make_run_db(tmp_path / f"{run_id}.sqlite", run_id), 1_700_000_000.0)
        results.merge_into_library(run_db, library)
    assert listed_names(library) == {"run-1": "flat 2023-11-14 22:13:20",
                                     "run-2": "flat 2023-11-14 22:13:20 (2)",
                                     "run-3": "flat 2023-11-14 22:13:20 (3)"}


def test_merging_again_adds_no_second_name(tmp_path):
    library = tmp_path / "library.sqlite"
    run_db = make_run_db(tmp_path / "one.sqlite", "run-1")
    results.merge_into_library(run_db, library)
    first = listed_names(library)
    results.merge_into_library(run_db, library)
    assert listed_names(library) == first
    assert rows(library, "SELECT count(*) FROM experiment_names") == [(1,)]


def test_summary_reports_status_reason_and_infected_count(tmp_path):
    run_db = make_run_db(tmp_path / "run.sqlite", "run-1")
    [summary] = results.summarize(run_db, ["run-1"])
    infections = summary.pop("infections")
    assert summary == {"id": "run-1", "status": "completed", "reason": "all_infected",
                       "nodes": 1, "infected": 1, "health": {"a": "infected"}}
    assert [(i["node"], i["by"]) for i in infections] == [("a", None)]


def test_summary_lists_who_infected_whom_in_the_order_it_happened(tmp_path):
    from observer import ExperimentStore
    path = tmp_path / "run.sqlite"
    store = ExperimentStore(path)
    healthy = {"health": "healthy", "peers": [], "online": True}
    store.start({name: dict(healthy) for name in "abcd"},
                [(name, f"inst-{name}") for name in "abcd"], run_id="run-1")
    store.record("run-1", "state", "a", {**healthy, "health": "infected"}, at=10.0)
    store.record("run-1", "state", "b", {**healthy, "health": "infected", "infected_by": "a"},
                 at=12.0)
    store.record("run-1", "state", "a", {**healthy, "health": "infected", "peers": ["b"]}, at=13.0)
    store.record("run-1", "state", "c", {**healthy, "health": "infected", "infected_by": "b"},
                 at=15.0)
    store.record("run-1", "offline", "c", {}, at=16.0)
    store.end("run-1")
    store.close()
    [summary] = results.summarize(path, ["run-1"])
    assert summary["infections"] == [
        {"node": "a", "by": None, "at": 10.0}, {"node": "b", "by": "a", "at": 12.0},
        {"node": "c", "by": "b", "at": 15.0}]
    assert summary["infected"] == 3 and summary["nodes"] == 4
    assert summary["health"] == {"a": "infected", "b": "infected", "c": "infected", "d": "healthy"}


# --- copy_out ---------------------------------------------------------------

def fake_virt_copy_out(produce=True):
    calls = []

    def runner(command, **kwargs):
        calls.append(command)
        if produce:
            make_run_db(Path(command[-1]) / "experiments.sqlite", "run-1")
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    return calls, runner


def test_copy_out_reads_the_stopped_disk_into_a_new_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(results.shutil, "which", lambda name: f"/usr/bin/{name}")
    calls, runner = fake_virt_copy_out()
    dest = tmp_path / "experiments" / "runs" / "20261116-120000"
    db = results.copy_out(tmp_path / "vm.qcow2", dest, runner=runner)
    assert db == dest / "experiments.sqlite" and db.is_file()
    assert calls == [["/usr/bin/virt-copy-out", "-a", str(tmp_path / "vm.qcow2"),
                      results.GUEST_DB_PATH, str(dest)]]


def test_copy_out_refuses_an_existing_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(results.shutil, "which", lambda name: f"/usr/bin/{name}")
    calls, runner = fake_virt_copy_out()
    dest = tmp_path / "runs" / "taken"
    dest.mkdir(parents=True)
    (dest / "experiments.sqlite").write_text("earlier results")
    with pytest.raises(results.ResultsError, match="already exists"):
        results.copy_out(tmp_path / "vm.qcow2", dest, runner=runner)
    assert calls == [] and (dest / "experiments.sqlite").read_text() == "earlier results"


def test_copy_out_reports_a_missing_tool_before_creating_anything(tmp_path, monkeypatch):
    monkeypatch.setattr(results.shutil, "which", lambda name: None)
    dest = tmp_path / "runs" / "new"
    with pytest.raises(results.ResultsError, match="libguestfs"):
        results.copy_out(tmp_path / "vm.qcow2", dest)
    assert not dest.exists()


@pytest.mark.parametrize("failure", ["tool-error", "no-database"])
def test_copy_out_failure_is_an_error_and_leaves_no_empty_folder(tmp_path, monkeypatch, failure):
    monkeypatch.setattr(results.shutil, "which", lambda name: f"/usr/bin/{name}")

    def runner(command, **kwargs):
        if failure == "tool-error":
            raise subprocess.CalledProcessError(1, command, stderr="no such file")
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    dest = tmp_path / "runs" / "new"
    with pytest.raises(results.ResultsError):
        results.copy_out(tmp_path / "vm.qcow2", dest, runner=runner)
    assert not dest.exists()


def test_missing_database_on_the_disk_says_the_experiment_never_started(tmp_path, monkeypatch):
    monkeypatch.setattr(results.shutil, "which", lambda name: f"/usr/bin/{name}")

    def runner(command, **kwargs):
        raise subprocess.CalledProcessError(
            1, command, stderr="libguestfs: error: copy_out: ... No such file or directory")

    dest = tmp_path / "runs" / "new"
    disk = tmp_path / "vm.qcow2"
    with pytest.raises(results.ExperimentNeverStarted) as caught:
        results.copy_out(disk, dest, runner=runner)
    message = str(caught.value)
    assert "never started" in message and "No such file" not in message
    assert f"virt-log -a {disk}" in message and "guest-control|podman" in message
    assert isinstance(caught.value, results.ResultsError)
    assert not dest.exists()


def test_copy_that_succeeds_without_a_database_also_means_never_started(tmp_path, monkeypatch):
    monkeypatch.setattr(results.shutil, "which", lambda name: f"/usr/bin/{name}")
    runner = lambda command, **kwargs: subprocess.CompletedProcess(command, 0, stdout="", stderr="")
    with pytest.raises(results.ExperimentNeverStarted):
        results.copy_out(tmp_path / "vm.qcow2", tmp_path / "runs" / "new", runner=runner)


def test_other_copy_failures_keep_the_raw_error(tmp_path, monkeypatch):
    monkeypatch.setattr(results.shutil, "which", lambda name: f"/usr/bin/{name}")

    def runner(command, **kwargs):
        raise subprocess.CalledProcessError(1, command, stderr="disk is locked")

    with pytest.raises(results.ResultsError, match="disk is locked") as caught:
        results.copy_out(tmp_path / "vm.qcow2", tmp_path / "runs" / "new", runner=runner)
    assert not isinstance(caught.value, results.ExperimentNeverStarted)


# --- copy_logs --------------------------------------------------------------

def test_copy_logs_brings_the_guest_log_folder_next_to_the_database(tmp_path, monkeypatch):
    monkeypatch.setattr(results.shutil, "which", lambda name: f"/usr/bin/{name}")
    calls = []

    def runner(command, **kwargs):
        calls.append(command)
        logs = Path(command[-1]) / "experiment-logs"
        logs.mkdir()
        (logs / "r1.log").write_text("forwarding enabled\n")
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    dest = tmp_path / "runs" / "20261120-120000"
    dest.mkdir(parents=True)
    disk = tmp_path / "vm.qcow2"
    logs = results.copy_logs(disk, dest, runner=runner)
    assert logs == dest / "experiment-logs"
    assert (logs / "r1.log").read_text() == "forwarding enabled\n"
    assert calls == [["/usr/bin/virt-copy-out", "-a", str(disk),
                      "/home/experiment/experiment-logs", str(dest)]]


@pytest.mark.parametrize("which, stderr", [
    (lambda name: f"/usr/bin/{name}", "libguestfs: error: copy_out: No such file or directory"),
    (lambda name: None, None),
])
def test_a_failed_log_copy_is_a_results_error(tmp_path, monkeypatch, which, stderr):
    monkeypatch.setattr(results.shutil, "which", which)

    def runner(command, **kwargs):
        raise subprocess.CalledProcessError(1, command, stderr=stderr)

    with pytest.raises(results.ResultsError):
        results.copy_logs(tmp_path / "vm.qcow2", tmp_path, runner=runner)
