"""Results leave the VM read-only and are merged into one library; nothing is overwritten."""
import sqlite3
import subprocess
from pathlib import Path

import pytest

from containment.host import results


def make_run_db(path, run_id, *, events=3, status="completed"):
    """Write a database exactly as the observer does, holding one experiment."""
    from observer import ExperimentStore
    store = ExperimentStore(path)
    store.start({"a": {"health": "healthy", "peers": [], "online": True}},
                [("a", f"inst-{run_id}")], run_id=run_id)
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


def test_summary_reports_status_reason_and_infected_count(tmp_path):
    run_db = make_run_db(tmp_path / "run.sqlite", "run-1")
    assert results.summarize(run_db, ["run-1"]) == [
        {"id": "run-1", "status": "completed", "reason": "all_infected", "nodes": 1, "infected": 1}]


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
