"""Experiments have unique names that people rename through the replay API."""
import json
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from containment.host import results
from tests.test_results import make_run_db


@pytest.fixture
def replay(tmp_path):
    """A replay observer over a library holding two merged experiments."""
    from observer import ObserverService

    library = tmp_path / "experiments" / "library.sqlite"
    results.merge_into_library(make_run_db(tmp_path / "one.sqlite", "run-1", topology="ring"), library)
    results.merge_into_library(make_run_db(tmp_path / "two.sqlite", "run-2", topology="star"), library)
    service = ObserverService(db_path=library, port=0, http_port=0,
                              output_root=tmp_path / "output")
    service.start()

    class Replay:
        output = tmp_path / "output"
        base = f"http://127.0.0.1:{service.http_address[1]}"

        def experiments(self):
            with urlopen(self.base + "/api/experiments", timeout=2) as response:
                return {run["id"]: run for run in json.load(response)}

        def rename(self, run_id, body, *, token=True):
            headers = {"Content-Type": "application/json"}
            if token:
                headers["X-Observer-Token"] = service.control_token
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            request = Request(f"{self.base}/api/experiments/{run_id}/name", data=data,
                              method="POST", headers=headers)
            try:
                with urlopen(request, timeout=2) as response:
                    return response.status, json.load(response)
            except HTTPError as error:
                return error.code, json.load(error)

        def snapshot(self, run_id, event, fmt, data, *, token=True):
            return self.snapshot_raw(run_id, f"event={event}&format={fmt}", data, token=token)

        def snapshot_raw(self, run_id, query, data, *, token=True):
            headers = {"Content-Type": "application/octet-stream"}
            if token:
                headers["X-Observer-Token"] = service.control_token
            request = Request(f"{self.base}/api/experiments/{run_id}/snapshot?{query}",
                              data=data, method="POST", headers=headers)
            try:
                with urlopen(request, timeout=2) as response:
                    return response.status, json.load(response)
            except HTTPError as error:
                return error.code, json.load(error)

    try:
        yield Replay()
    finally:
        service.close()


def test_listed_experiments_carry_their_name_and_topology(replay):
    listed = replay.experiments()
    assert listed["run-1"]["topology"] == "ring"
    assert listed["run-1"]["name"].startswith("ring ")
    assert listed["run-2"]["name"].startswith("star ")


def test_rename_changes_the_listed_name(replay):
    assert replay.rename("run-1", {"name": "Ring baseline"}) == (
        200, {"id": "run-1", "name": "Ring baseline"})
    assert replay.experiments()["run-1"]["name"] == "Ring baseline"


def test_rename_moves_the_output_folder(replay):
    old = replay.output / results.experiment_names.slugify(replay.experiments()["run-1"]["name"])
    old.mkdir(parents=True)
    (old / "summary.tex").write_text("table")
    assert replay.rename("run-1", {"name": "Ring baseline"})[0] == 200
    assert not old.exists()
    assert (replay.output / "ring-baseline" / "summary.tex").read_text() == "table"


@pytest.mark.parametrize("name, message", [
    ("", "empty"),
    ("   ", "empty"),
    ("x" * 121, "120"),
    (None, "already"),  # the other experiment's name
])
def test_rename_rejects_empty_long_and_duplicate_names(replay, name, message):
    before = replay.experiments()
    if name is None:
        name = before["run-2"]["name"]
    status, body = replay.rename("run-1", {"name": name})
    assert status == 409 and message in body["error"]
    assert replay.experiments() == before


def test_a_name_of_exactly_120_characters_is_accepted(replay):
    assert replay.rename("run-1", {"name": "x" * 120})[0] == 200


def test_rename_without_the_token_is_forbidden(replay):
    before = replay.experiments()
    assert replay.rename("run-1", {"name": "Sneaky"}, token=False)[0] == 403
    assert replay.experiments() == before


def test_rename_of_an_unknown_experiment_or_a_malformed_body(replay):
    assert replay.rename("missing", {"name": "Anything"})[0] == 404
    assert replay.rename("run-1", b"not json")[0] == 400
    assert replay.rename("run-1", {"name": 7})[0] == 400


def test_rename_refuses_to_merge_into_another_output_folder(replay):
    """Two names can share a slug; their folders must never be mixed."""
    old = replay.output / results.experiment_names.slugify(replay.experiments()["run-1"]["name"])
    old.mkdir(parents=True)
    (replay.output / "ring-baseline").mkdir()
    before = replay.experiments()
    status, body = replay.rename("run-1", {"name": "Ring  Baseline"})
    assert status == 409 and "ring-baseline" in body["error"]
    assert replay.experiments() == before and old.is_dir()


def test_failed_folder_move_keeps_the_old_name(replay, monkeypatch):
    old = replay.output / results.experiment_names.slugify(replay.experiments()["run-1"]["name"])
    old.mkdir(parents=True)
    before = replay.experiments()

    def refuse(*_):
        raise PermissionError("read-only output folder")

    monkeypatch.setattr(results.experiment_names.os, "rename", refuse)
    status, body = replay.rename("run-1", {"name": "Ring baseline"})
    assert status == 500 and "read-only output folder" in body["error"]
    assert "not renamed" in body["error"]
    assert replay.experiments() == before and old.is_dir()


def test_merging_again_keeps_a_renamed_experiment_name(replay, tmp_path):
    assert replay.rename("run-1", {"name": "Ring baseline"})[0] == 200
    library = tmp_path / "experiments" / "library.sqlite"
    results.merge_into_library(tmp_path / "one.sqlite", library)
    results.merge_into_library(make_run_db(tmp_path / "three.sqlite", "run-3"), library)
    listed = replay.experiments()
    assert listed["run-1"]["name"] == "Ring baseline"
    assert listed["run-3"]["name"].startswith("flat ")



# --- One output folder per experiment ------------------------------------------------

PNG = b"\x89PNG\r\n\x1a\n" + b"synthetic"
PDF = b"%PDF-1.4\n" + b"synthetic-1"


def library_execute(tmp_path, query, params=()):
    import sqlite3
    with sqlite3.connect(tmp_path / "experiments" / "library.sqlite") as db:
        db.execute(query, params)


def test_rename_rejects_a_name_sharing_another_experiments_folder_before_it_exists(replay):
    assert replay.rename("run-2", {"name": "Ring Test"})[0] == 200
    status, body = replay.rename("run-1", {"name": "ring-test"})
    assert status == 409 and "ring-test" in body["error"]
    assert not replay.output.exists()


@pytest.mark.parametrize("name", ["comparisons", "Comparisons!"])
def test_rename_rejects_a_name_whose_folder_is_where_comparisons_go(replay, name):
    status, body = replay.rename("run-1", {"name": name})
    assert status == 409 and "comparisons" in body["error"]


def test_default_names_never_share_a_folder(tmp_path):
    import sqlite3
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE runs (id TEXT PRIMARY KEY, topology TEXT, started REAL)")
    db.execute("INSERT INTO runs VALUES ('a','Ring',0),('b','ring',0)")
    results.experiment_names.name_unnamed_experiments(db)
    names = dict(db.execute("SELECT run_id,name FROM experiment_names"))
    slugs = {results.experiment_names.slugify(name) for name in names.values()}
    assert len(slugs) == 2 and names["b"].endswith(" (2)")


def test_snapshot_is_saved_in_the_experiments_own_folder(replay):
    assert replay.rename("run-1", {"name": "Ring baseline"})[0] == 200
    status, body = replay.snapshot("run-1", 1, "pdf", PDF)
    assert status == 200 and body == {
        "id": "run-1", "name": "Ring baseline", "path": "ring-baseline/snapshot-event-00001.pdf"}
    assert (replay.output / "ring-baseline" / "snapshot-event-00001.pdf").read_bytes() == PDF
    assert replay.snapshot("run-1", 1, "png", PNG)[0] == 200
    assert sorted(p.name for p in replay.output.iterdir()) == ["ring-baseline"]


def test_the_same_moment_overwrites_and_another_moment_adds(replay):
    replay.rename("run-1", {"name": "Ring baseline"})
    folder = replay.output / "ring-baseline"
    replay.snapshot("run-1", 1, "pdf", PDF)
    replay.snapshot("run-1", 1, "pdf", PDF.replace(b"-1", b"-2"))
    replay.snapshot("run-1", 2, "pdf", PDF)
    assert sorted(p.name for p in folder.iterdir()) == [
        "snapshot-event-00001.pdf", "snapshot-event-00002.pdf"]
    assert b"synthetic-2" in (folder / "snapshot-event-00001.pdf").read_bytes()


def test_two_experiments_snapshots_never_mix(replay):
    replay.rename("run-1", {"name": "Alpha"})
    replay.rename("run-2", {"name": "Beta"})
    replay.snapshot("run-1", 1, "pdf", PDF)
    replay.snapshot("run-2", 2, "png", PNG)
    assert [p.name for p in (replay.output / "alpha").iterdir()] == ["snapshot-event-00001.pdf"]
    assert [p.name for p in (replay.output / "beta").iterdir()] == ["snapshot-event-00002.png"]


def test_an_unnamed_experiment_gets_its_default_name_on_export(replay, tmp_path):
    library_execute(tmp_path, "DELETE FROM experiment_names WHERE run_id='run-1'")
    assert replay.experiments()["run-1"]["name"] is None
    status, body = replay.snapshot("run-1", 0, "pdf", PDF)
    assert status == 200 and body["name"].startswith("ring ")
    assert replay.experiments()["run-1"]["name"] == body["name"]
    assert (replay.output / body["path"]).read_bytes() == PDF


def test_export_refuses_names_that_already_share_a_folder(replay, tmp_path):
    library_execute(tmp_path, "UPDATE experiment_names SET name='Clash' WHERE run_id='run-1'")
    library_execute(tmp_path, "UPDATE experiment_names SET name='clash' WHERE run_id='run-2'")
    status, body = replay.snapshot("run-1", 1, "pdf", PDF)
    assert status == 409 and "rename" in body["error"]
    assert not replay.output.exists()


def test_snapshots_move_with_a_rename(replay):
    replay.rename("run-1", {"name": "Before"})
    replay.snapshot("run-1", 1, "png", PNG)
    assert replay.rename("run-1", {"name": "After"})[0] == 200
    assert (replay.output / "after" / "snapshot-event-00001.png").read_bytes() == PNG
    assert not (replay.output / "before").exists()


@pytest.mark.parametrize("run_id, query, data, expected", [
    ("missing", "event=0&format=pdf", PDF, 404),
    ("run-1", "event=0&format=gif", PDF, 400),
    ("run-1", "event=0&format=svg", b'<svg xmlns="http://www.w3.org/2000/svg"/>', 400),
    ("run-1", "event=x&format=pdf", PDF, 400),
    ("run-1", "event=-1&format=pdf", PDF, 400),
    ("run-1", "event=999&format=pdf", PDF, 400),
    ("run-1", "event=0&format=png", b"not a png", 400),
    ("run-1", "event=0&format=png", PDF, 400),
    ("run-1", "event=0&format=pdf", b"not a pdf", 400),
    ("run-1", "event=0&format=pdf", PNG, 400),
    ("run-1", "event=0&format=pdf", b"", 400),
])
def test_snapshot_rejects_bad_requests(replay, run_id, query, data, expected):
    assert replay.snapshot_raw(run_id, query, data)[0] == expected
    assert not replay.output.exists()


def test_oversized_snapshot_is_rejected(replay, monkeypatch):
    import observer
    monkeypatch.setattr(observer, "MAX_SNAPSHOT_BYTES", len(PNG) - 1)
    assert replay.snapshot("run-1", 0, "png", PNG)[0] == 400
    assert not replay.output.exists()


def test_snapshot_without_the_token_is_forbidden(replay):
    assert replay.snapshot("run-1", 0, "pdf", PDF, token=False)[0] == 403
    assert not replay.output.exists()


# --- A kept output folder reserves its slug -------------------------------------------


def test_default_naming_skips_a_slug_whose_output_folder_exists(tmp_path):
    import sqlite3
    from datetime import datetime
    names = results.experiment_names
    started = datetime(2026, 11, 18, 10, 0, 0).timestamp()
    # A deleted experiment's analysis output is kept on disk.
    (tmp_path / "output" / "flat-2026-11-18-10-00-00").mkdir(parents=True)
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE runs (id TEXT PRIMARY KEY, topology TEXT, started REAL)")
    db.execute("INSERT INTO runs VALUES ('a','flat',?)", (started,))
    names.name_unnamed_experiments(db, output_root=tmp_path / "output")
    assert db.execute("SELECT name FROM experiment_names").fetchone() == (
        "flat 2026-11-18 10:00:00 (2)",)


def test_output_folder_lookup_skips_an_existing_folder_for_an_unnamed_experiment(tmp_path):
    import sqlite3
    names = results.experiment_names
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE runs (id TEXT PRIMARY KEY, topology TEXT, started REAL)")
    db.execute("INSERT INTO runs VALUES ('a','ring',0)")
    taken = tmp_path / names.slugify(names.default_name("ring", 0))
    taken.mkdir()
    name, folder = names.output_folder(db, "a", tmp_path)
    assert name.endswith(" (2)") and folder != taken


def test_the_merge_passes_the_output_root_through(tmp_path):
    run_db = make_run_db(tmp_path / "one.sqlite", "run-1", topology="ring")
    import sqlite3
    with sqlite3.connect(run_db) as db:
        started = db.execute("SELECT started FROM runs").fetchone()[0]
    names = results.experiment_names
    (tmp_path / "output" / names.slugify(names.default_name("ring", started))).mkdir(parents=True)
    library = tmp_path / "experiments" / "library.sqlite"
    results.merge_into_library(run_db, library, output_root=tmp_path / "output")
    with sqlite3.connect(library) as db:
        assert db.execute("SELECT name FROM experiment_names").fetchone()[0].endswith(" (2)")


def test_the_default_output_root_is_output_under_the_current_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert results.experiment_names.default_output_root() == tmp_path / "output"


def test_sync_names_new_experiments_around_kept_output_folders(tmp_path, monkeypatch):
    from containment import run_experiment
    run_db = make_run_db(tmp_path / "vm.sqlite", "run-1", topology="ring")
    import sqlite3
    with sqlite3.connect(run_db) as db:
        started = db.execute("SELECT started FROM runs").fetchone()[0]
    names = results.experiment_names
    monkeypatch.chdir(tmp_path)
    (tmp_path / "output" / names.slugify(names.default_name("ring", started))).mkdir(parents=True)

    def copy_out(disk, folder):
        folder.mkdir(parents=True)
        (folder / "experiments.sqlite").write_bytes(run_db.read_bytes())
        return folder / "experiments.sqlite"

    monkeypatch.setattr(run_experiment.results, "copy_out", copy_out)
    *_, library = run_experiment.sync_results(tmp_path / "experiments", "disk.qcow2")
    with sqlite3.connect(library) as db:
        assert db.execute("SELECT name FROM experiment_names").fetchone()[0].endswith(" (2)")
