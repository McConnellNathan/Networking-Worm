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

