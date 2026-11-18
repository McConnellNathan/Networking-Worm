"""Deleting an experiment and clearing the library, against temporary libraries only."""
import os
import sqlite3

import pytest

import experiment_library
import experiment_names
from containment.host import results
from tests.test_results import make_run_db

TABLES = ("runs", "participants", "events", "experiment_names")


def run_ids(db, table):
    key = "id" if table == "runs" else "run_id"
    return {row[0] for row in db.execute(f"SELECT {key} FROM {table}")}


def raw_copy(experiments_dir, stamp, *run_ids_in_copy):
    """A copied-out folder holding the given experiments, as sync_results leaves it."""
    folder = experiments_dir / "runs" / stamp
    folder.mkdir(parents=True)
    database = folder / "experiments.sqlite"
    for run_id in run_ids_in_copy:
        # make_run_db appends to an existing observer database.
        make_run_db(database, run_id)
    return folder


@pytest.fixture
def library(tmp_path):
    """experiments/ with three merged experiments: run-1 and run-2 share one raw copy."""
    experiments = tmp_path / "experiments"
    shared = raw_copy(experiments, "20261118-100000", "run-1", "run-2")
    alone = raw_copy(experiments, "20261118-110000", "run-3")
    library = experiments / "library.sqlite"
    for folder in (shared, alone):
        results.merge_into_library(folder / "experiments.sqlite", library)
    db = sqlite3.connect(library)
    yield experiments, db
    db.close()


def test_delete_removes_every_row_of_that_experiment_and_keeps_the_others(library):
    experiments, db = library
    experiment_library.delete_experiment(db, "run-3", experiments)
    for table in TABLES:
        assert run_ids(db, table) == {"run-1", "run-2"}, table


def test_deleting_an_unknown_experiment_raises_and_changes_nothing(library):
    experiments, db = library
    with pytest.raises(experiment_names.UnknownExperiment):
        experiment_library.delete_experiment(db, "nope", experiments)
    assert run_ids(db, "runs") == {"run-1", "run-2", "run-3"}


def test_a_raw_copy_is_removed_once_it_holds_no_experiment_in_the_library(library):
    experiments, db = library
    result = experiment_library.delete_experiment(db, "run-3", experiments)
    assert result == {"removed": ["20261118-110000"], "kept": ["20261118-100000"]}
    assert not (experiments / "runs" / "20261118-110000").exists()


def test_a_two_run_raw_copy_is_kept_until_both_runs_are_deleted(library):
    experiments, db = library
    shared = experiments / "runs" / "20261118-100000"
    first = experiment_library.delete_experiment(db, "run-1", experiments)
    assert "20261118-100000" in first["kept"] and shared.is_dir()
    second = experiment_library.delete_experiment(db, "run-2", experiments)
    assert "20261118-100000" in second["removed"] and not shared.exists()


def test_a_deleted_experiment_stays_deleted_after_the_next_sync(library):
    experiments, db = library
    experiment_library.delete_experiment(db, "run-3", experiments)
    db.close()
    # Every raw copy left on disk is merged again, as a manual re-merge would.
    for folder in (experiments / "runs").iterdir():
        results.merge_into_library(folder / "experiments.sqlite", experiments / "library.sqlite")
    with sqlite3.connect(experiments / "library.sqlite") as again:
        assert run_ids(again, "runs") == {"run-1", "run-2"}


def test_unreadable_symlinked_and_oddly_named_folders_are_untouched(library, tmp_path):
    experiments, db = library
    runs = experiments / "runs"
    unreadable = runs / "20261118-120000"
    unreadable.mkdir()
    (unreadable / "experiments.sqlite").write_bytes(b"not a database")
    empty = runs / "20261118-130000"
    empty.mkdir()
    odd = runs / "keep-me"
    odd.mkdir()
    (odd / "experiments.sqlite").write_bytes(
        (runs / "20261118-110000" / "experiments.sqlite").read_bytes())
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "experiments.sqlite").write_bytes(
        (runs / "20261118-110000" / "experiments.sqlite").read_bytes())
    link = runs / "20261118-140000"
    link.symlink_to(elsewhere, target_is_directory=True)
    report = runs / "isolation_report_20261118-100000.json"
    report.write_text("{}")

    result = experiment_library.delete_experiment(db, "run-3", experiments)

    for kept in (unreadable, empty, odd, link):
        assert os.path.lexists(kept) and kept.name in result["kept"], kept.name
    assert (elsewhere / "experiments.sqlite").is_file() and report.is_file()
    assert result["removed"] == ["20261118-110000"]


def test_delete_never_touches_output_folders(library, tmp_path):
    experiments, db = library
    output = tmp_path / "output"
    folder = output / "flat-2026-11-18"
    folder.mkdir(parents=True)
    (folder / "snapshot-event-00001.svg").write_text("<svg/>")
    experiment_library.delete_experiment(db, "run-3", experiments)
    assert (folder / "snapshot-event-00001.svg").is_file()


def test_prune_with_no_raw_copy_folder_removes_nothing(tmp_path):
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE runs (id TEXT PRIMARY KEY)")
    assert experiment_library.prune_raw_copies(db, tmp_path / "experiments") == {
        "removed": [], "kept": []}


def test_clearing_removes_the_library_and_raw_copies_but_keeps_the_rest(library, tmp_path):
    experiments, db = library
    db.close()
    for suffix in ("-wal", "-shm", "-journal"):
        (experiments / f"library.sqlite{suffix}").write_bytes(b"")
    marker = experiments / "unsynced.json"
    marker.write_text('{"disk": "/var/lib/libvirt/images/x.qcow2"}')
    output = tmp_path / "output" / "flat-2026-11-18"
    output.mkdir(parents=True)

    experiment_library.clear_library(experiments)

    assert sorted(path.name for path in experiments.iterdir()) == ["unsynced.json"]
    assert marker.read_text().startswith('{"disk"') and output.is_dir()


def test_clearing_a_symlinked_raw_copy_folder_leaves_its_target(tmp_path):
    experiments = tmp_path / "experiments"
    experiments.mkdir()
    target = tmp_path / "target"
    target.mkdir()
    (target / "keep").write_text("x")
    (experiments / "runs").symlink_to(target, target_is_directory=True)
    experiment_library.clear_library(experiments)
    assert not os.path.lexists(experiments / "runs") and (target / "keep").is_file()


def test_clearing_takes_no_exclusive_lock_while_a_replay_holds_it(tmp_path):
    experiments = tmp_path / "experiments"
    experiments.mkdir()
    with experiment_library.hold_shared(experiments):
        assert experiment_library.try_exclusive(experiments) is None
    lock = experiment_library.try_exclusive(experiments)
    assert lock is not None
    with lock:
        with pytest.raises(experiment_library.LibraryBusy):
            with experiment_library.hold_shared(experiments):
                pass
    # Released on leaving the block, so the next one succeeds.
    with experiment_library.try_exclusive(experiments):
        pass


def test_two_replays_share_the_lock(tmp_path):
    experiments = tmp_path / "experiments"
    experiments.mkdir()
    with experiment_library.hold_shared(experiments), experiment_library.hold_shared(experiments):
        assert experiment_library.try_exclusive(experiments) is None


def test_a_raw_copy_that_cannot_be_removed_is_reported_kept_after_the_delete(library, monkeypatch):
    experiments, db = library

    def refuse(path, *args, **kwargs):
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr(experiment_library.shutil, "rmtree", refuse)
    result = experiment_library.delete_experiment(db, "run-3", experiments)
    assert result == {"removed": [], "kept": ["20261118-100000", "20261118-110000"]}
    assert run_ids(db, "runs") == {"run-1", "run-2"}
