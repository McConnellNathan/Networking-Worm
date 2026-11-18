"""clear_experiments.py (`make clear-experiments`), against temporary experiments folders only."""
import sqlite3

import pytest

import experiment_library
from containment.host import clear_experiments, results
from tests.test_results import make_run_db


@pytest.fixture
def experiments(tmp_path):
    """experiments/ with two merged experiments, their raw copies and a pending one."""
    folder = tmp_path / "experiments"
    for stamp, run_id in (("20261118-100000", "run-1"), ("20261118-110000", "run-2")):
        raw = folder / "runs" / stamp
        raw.mkdir(parents=True)
        results.merge_into_library(make_run_db(raw / "experiments.sqlite", run_id),
                                   folder / "library.sqlite")
    (folder / "unsynced.json").write_text('{"disk": "/var/lib/libvirt/images/x.qcow2"}')
    return folder


def run(folder, *args, answer=None, tty=True):
    asked = []

    def prompt(text):
        asked.append(text)
        return answer

    code = clear_experiments.main(["--experiments-dir", str(folder), *args],
                                  prompt=prompt, isatty=lambda: tty)
    return code, asked


def test_it_lists_what_it_removes_and_what_it_keeps_before_asking(experiments, capsys):
    code, asked = run(experiments, answer="n")
    out = capsys.readouterr().out
    assert code == 1 and len(asked) == 1
    assert str(experiments / "library.sqlite") in out and "2 experiments" in out
    assert str(experiments / "runs") in out
    assert "output" in out and "VM disk" in out and "kept" in out
    assert "Nothing removed" in out
    assert (experiments / "library.sqlite").is_file() and (experiments / "runs").is_dir()


def test_answering_yes_clears_the_library_and_keeps_the_unsynced_marker(experiments):
    code, _ = run(experiments, answer="y")
    assert code == 0
    assert not (experiments / "library.sqlite").exists() and not (experiments / "runs").exists()
    assert (experiments / "unsynced.json").read_text().startswith('{"disk"')


def test_yes_skips_the_prompt(experiments):
    code, asked = run(experiments, "--yes")
    assert code == 0 and asked == []
    assert not (experiments / "library.sqlite").exists()


def test_without_a_terminal_it_asks_for_yes_and_removes_nothing(experiments, capsys):
    code, asked = run(experiments, tty=False)
    assert code == 1 and asked == []
    assert "YES=1" in capsys.readouterr().err
    assert (experiments / "library.sqlite").is_file()


def test_it_refuses_while_a_replay_is_open(experiments, capsys):
    with experiment_library.hold_shared(experiments):
        code, asked = run(experiments, "--yes")
    assert code == 1 and asked == []
    assert "Exit button" in capsys.readouterr().err
    assert (experiments / "library.sqlite").is_file() and (experiments / "runs").is_dir()


def test_a_crashed_replay_does_not_block_clearing(experiments):
    # The lock file outlives the replay; only a held flock refuses.
    with experiment_library.hold_shared(experiments):
        pass
    assert (experiments / experiment_library.LOCK_NAME).exists()
    assert run(experiments, "--yes")[0] == 0


@pytest.mark.parametrize("setup", ["missing", "empty", "marker-only"])
def test_nothing_to_clear_succeeds_without_asking(tmp_path, setup, capsys):
    folder = tmp_path / "experiments"
    if setup != "missing":
        folder.mkdir()
    if setup == "marker-only":
        (folder / "unsynced.json").write_text("{}")
    code, asked = run(folder)
    assert code == 0 and asked == []
    assert "Nothing to clear" in capsys.readouterr().out
    if setup == "marker-only":
        assert (folder / "unsynced.json").is_file()


def test_running_it_twice_is_harmless(experiments):
    assert run(experiments, "--yes")[0] == 0
    assert run(experiments, "--yes")[0] == 0


def test_an_unreadable_library_is_still_listed_and_cleared(tmp_path, capsys):
    folder = tmp_path / "experiments"
    folder.mkdir()
    (folder / "library.sqlite").write_bytes(b"not a database")
    code, _ = run(folder, "--yes")
    assert code == 0 and "unreadable" in capsys.readouterr().out
    assert not (folder / "library.sqlite").exists()


def test_output_folders_are_untouched(experiments, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    snapshot = tmp_path / "output" / "flat" / "snapshot-event-00001.svg"
    snapshot.parent.mkdir(parents=True)
    snapshot.write_text("<svg/>")
    assert run(experiments, "--yes")[0] == 0
    assert snapshot.is_file()


def test_the_default_folder_is_experiments_under_the_current_directory(experiments, monkeypatch):
    monkeypatch.chdir(experiments.parent)
    assert clear_experiments.main(["--yes"], prompt=None, isatty=lambda: True) == 0
    assert not (experiments / "library.sqlite").exists()


def test_the_library_is_counted_without_being_changed(experiments):
    before = (experiments / "library.sqlite").read_bytes()
    run(experiments, answer="n")
    assert (experiments / "library.sqlite").read_bytes() == before
    with sqlite3.connect(experiments / "library.sqlite") as db:
        assert db.execute("SELECT count(*) FROM runs").fetchone() == (2,)
