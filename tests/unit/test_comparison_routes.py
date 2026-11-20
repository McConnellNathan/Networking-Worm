"""``POST /api/comparisons``; ``analysis.compare`` is a double, no matplotlib needed.

The route takes the chosen experiment IDs, needs the control token because it
writes files, and returns the comparison's manifest. Its files are served from
``GET /output/comparisons/<slug>/<file>``, only when that manifest lists them.
"""
import http.client
import json

import pytest

import analysis
import experiment_names
from analysis.comparison import ComparisonFolderHeld, SelectionRejected

FILES = ["growth_comparison.pdf", "growth_comparison.png"]
PNG = b"\x89PNG\r\n\x1a\nnot really a chart"


def fake_compare(calls):
    """Stands in for ``analysis.compare``: writes a manifest and synthetic files."""
    def compare(library, run_ids, output_root=None, force=False):
        calls.append(list(run_ids))
        if not 2 <= len(run_ids) <= 8:
            raise SelectionRejected("a comparison needs 2 to 8 different experiments")
        for run_id in run_ids:
            if run_id not in ("run-1", "run-2"):
                raise experiment_names.UnknownExperiment(run_id)
        folder = output_root / "comparisons" / "one--two"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "growth_comparison.png").write_bytes(PNG)
        (folder / "growth_comparison.pdf").write_bytes(b"%PDF-1.4 chart")
        (folder / "manifest.json").write_text(json.dumps({
            "kind": "comparison", "analysis_version": analysis.ANALYSIS_VERSION, "files": FILES,
            "experiments": [{"run_id": run_id, "name": run_id} for run_id in sorted(run_ids)]}))
        return folder
    return compare


@pytest.fixture
def replay(tmp_path, monkeypatch):
    """A replay over a library holding run-1 and run-2, its output root under tmp_path/output."""
    from containment.host import results
    from observer import ObserverService
    from tests.test_results import make_run_db

    library = tmp_path / "experiments" / "library.sqlite"
    (tmp_path / "raw").mkdir()
    for run_id in ("run-1", "run-2"):
        results.merge_into_library(make_run_db(tmp_path / "raw" / f"{run_id}.sqlite", run_id), library)
    calls = []
    monkeypatch.setattr(analysis, "compare", fake_compare(calls))
    service = ObserverService(db_path=library, port=0, http_port=0, output_root=tmp_path / "output")
    service.start()

    class Replay:
        output_root = tmp_path / "output"
        compared = calls

        def request(self, method, path, body=None, *, token=True):
            """``(status, headers, body bytes)``; the path is sent exactly as given."""
            headers = {"Content-Type": "application/json"}
            if token:
                headers["X-Observer-Token"] = service.control_token
            data = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
            connection = http.client.HTTPConnection("127.0.0.1", service.http_address[1], timeout=5)
            try:
                connection.request(method, path, body=data, headers=headers)
                response = connection.getresponse()
                return response.status, dict(response.getheaders()), response.read()
            finally:
                connection.close()

        def compare(self, body, **kwargs):
            status, _, raw = self.request("POST", "/api/comparisons", body, **kwargs)
            return status, json.loads(raw)

    try:
        yield Replay()
    finally:
        service.close()


def test_comparing_returns_the_manifest_with_its_folder(replay):
    status, manifest = replay.compare({"experiments": ["run-2", "run-1"]})

    assert status == 200
    assert manifest["slug"] == "one--two" and manifest["files"] == FILES
    assert [item["run_id"] for item in manifest["experiments"]] == ["run-1", "run-2"]
    assert replay.compared == [["run-2", "run-1"]]


def test_a_comparison_without_the_token_is_refused_and_nothing_is_written(replay):
    status, body = replay.compare({"experiments": ["run-1", "run-2"]}, token=False)

    assert status == 403 and "token" in body["error"]
    assert replay.compared == []
    assert not replay.output_root.exists()


@pytest.mark.parametrize("body", [b"", b"{not json", [], {"experiments": "run-1"}, {"experiments": [1, 2]},
                                  {"other": []}])
def test_a_malformed_body_is_a_bad_request(replay, body):
    status, answer = replay.compare(body)
    assert status == 400 and "experiments" in answer["error"]
    assert replay.compared == []


def test_too_few_experiments_are_a_bad_request_saying_why(replay):
    status, body = replay.compare({"experiments": ["run-1"]})
    assert status == 400 and "2 to 8" in body["error"]


def test_an_unknown_experiment_is_not_found(replay):
    status, body = replay.compare({"experiments": ["run-1", "nope"]})
    assert status == 404 and "not found" in body["error"]


def test_a_folder_held_by_other_experiments_is_a_conflict(replay, monkeypatch):
    def held(*_args, **_kwargs):
        raise ComparisonFolderHeld("the comparison folder x holds another set")
    monkeypatch.setattr(analysis, "compare", held)
    status, body = replay.compare({"experiments": ["run-1", "run-2"]})
    assert status == 409 and "another set" in body["error"]


def test_the_comparisons_chart_and_pdf_are_served_from_its_folder(replay):
    _, manifest = replay.compare({"experiments": ["run-1", "run-2"]})

    status, headers, body = replay.request("GET", f"/output/comparisons/{manifest['slug']}/growth_comparison.png")
    assert status == 200 and body == PNG and headers["Content-Type"] == "image/png"
    status, headers, _ = replay.request("GET", f"/output/comparisons/{manifest['slug']}/growth_comparison.pdf")
    assert status == 200
    assert headers["Content-Disposition"] == 'attachment; filename="growth_comparison.pdf"'


@pytest.mark.parametrize("path", [
    "/output/comparisons/SLUG/manifest.json",
    "/output/comparisons/SLUG/unlisted.png",
    "/output/comparisons/missing/growth_comparison.png",
])
def test_only_files_the_comparisons_manifest_lists_are_served(replay, path):
    _, manifest = replay.compare({"experiments": ["run-1", "run-2"]})
    (replay.output_root / "comparisons" / manifest["slug"] / "unlisted.png").write_bytes(PNG)
    assert replay.request("GET", path.replace("SLUG", manifest["slug"]))[0] == 404


@pytest.mark.parametrize("path", [
    "/output/comparisons/%2e%2e/growth_comparison.png",
    "/output/comparisons/SLUG/..%2fmanifest.json",
    "/output/other/SLUG/growth_comparison.png",
    "/output/comparisons/SLUG/growth_comparison.png/extra",
])
def test_traversal_and_malformed_comparison_paths_are_rejected(replay, path):
    _, manifest = replay.compare({"experiments": ["run-1", "run-2"]})
    status, _, body = replay.request("GET", path.replace("SLUG", manifest["slug"]))
    assert status in (400, 404) and PNG not in body
