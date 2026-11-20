"""The replay's read-only analysis routes; ``analysis.generate`` is a double, no matplotlib needed.

``GET /api/experiments/<id>/analysis`` returns the experiment's manifest, making
its output first when it is missing. ``GET /output/<slug>/<file>`` serves only
files that manifest lists, from inside the output root.
"""
import http.client
import json

import pytest

import analysis
from analysis.history import AnalysisError, open_library

FILES = ["topology.pdf", "topology.png", "summary.tex", "summary.json", "summary.html"]
PNG = b"\x89PNG\r\n\x1a\nnot really a picture"


def fake_generate(calls):
    """Stands in for ``analysis.generate``: writes a manifest and synthetic files."""
    def generate(library, run_id, output_root=None, force=False):
        calls.append(run_id)
        with open_library(library) as store:
            name, folder = store.output_folder(run_id, output_root)
        folder.mkdir(parents=True, exist_ok=True)
        for filename in FILES:
            body = PNG if filename.endswith(".png") else f"{filename} of {name}".encode()
            (folder / filename).write_bytes(body)
        (folder / "manifest.json").write_text(
            json.dumps({"run_id": run_id, "name": name, "files": FILES,
                        "analysis_version": analysis.ANALYSIS_VERSION}), encoding="utf-8")
        return folder
    return generate


@pytest.fixture
def replay(tmp_path, monkeypatch):
    """A replay over a library holding run-1, its output root under tmp_path/output."""
    from containment.host import results
    from observer import ObserverService
    from tests.test_results import make_run_db

    library = tmp_path / "experiments" / "library.sqlite"
    (tmp_path / "raw").mkdir()
    results.merge_into_library(make_run_db(tmp_path / "raw" / "run.sqlite", "run-1"), library)
    calls = []
    monkeypatch.setattr(analysis, "generate", fake_generate(calls))
    service = ObserverService(db_path=library, port=0, http_port=0, output_root=tmp_path / "output")
    service.start()

    class Replay:
        output_root = tmp_path / "output"
        generated = calls

        def __init__(self):
            self.service = service

        def get(self, path):
            """``(status, headers, body bytes)``; the path is sent exactly as given."""
            connection = http.client.HTTPConnection("127.0.0.1", service.http_address[1], timeout=5)
            try:
                connection.request("GET", path)
                response = connection.getresponse()
                return response.status, dict(response.getheaders()), response.read()
            finally:
                connection.close()

        def manifest(self, run_id="run-1"):
            status, _, body = self.get(f"/api/experiments/{run_id}/analysis")
            return status, json.loads(body)

    try:
        yield Replay()
    finally:
        service.close()


def test_a_missing_output_is_generated_on_the_first_request_and_reused_on_the_second(replay):
    status, first = replay.manifest()
    assert status == 200
    assert first["run_id"] == "run-1" and first["files"] == FILES
    assert replay.generated == ["run-1"]
    assert (replay.output_root / first["slug"] / "manifest.json").is_file()

    status, second = replay.manifest()
    assert status == 200 and second == first
    assert replay.generated == ["run-1"], "the output already made is reused"


def test_without_matplotlib_the_manifest_request_says_how_to_install_it(replay, monkeypatch):
    def missing(*_args, **_kwargs):
        raise AnalysisError("matplotlib is not installed; install it with: "
                            "python3 -m pip install --user matplotlib")
    monkeypatch.setattr(analysis, "generate", missing)
    status, body = replay.manifest()
    assert status == 503
    assert "matplotlib is not installed" in body["error"]
    assert "pip install --user matplotlib" in body["error"]


def test_an_unknown_experiment_has_no_analysis(replay):
    assert replay.manifest("nope") == (404, {"error": "experiment not found"})
    assert replay.generated == []


def test_a_folder_holding_another_experiments_output_is_refused_not_overwritten(replay):
    # ADR 0006: a deleted experiment's kept output folder stays its own.
    _, first = replay.manifest()
    folder = replay.output_root / first["slug"]
    (folder / "manifest.json").write_text(json.dumps({"run_id": "deleted-run", "files": FILES}))
    (folder / "topology.png").write_bytes(b"the deleted experiment's figure")
    status, body = replay.manifest()
    assert status == 409 and "another experiment" in body["error"]
    assert replay.generated == ["run-1"], "nothing is regenerated into it"
    assert (folder / "topology.png").read_bytes() == b"the deleted experiment's figure"


@pytest.mark.parametrize("version", [None, analysis.ANALYSIS_VERSION - 1])
def test_output_from_an_older_analysis_version_is_regenerated(replay, version):
    _, first = replay.manifest()
    path = replay.output_root / first["slug"] / "manifest.json"
    old = {"run_id": "run-1", "name": first["name"], "files": FILES}
    if version is not None:
        old["analysis_version"] = version
    path.write_text(json.dumps(old))

    status, again = replay.manifest()

    assert status == 200 and again["analysis_version"] == analysis.ANALYSIS_VERSION
    assert replay.generated == ["run-1", "run-1"]


def test_an_old_folder_of_another_experiment_is_refused_whatever_its_version(replay):
    _, first = replay.manifest()
    folder = replay.output_root / first["slug"]
    (folder / "manifest.json").write_text(json.dumps({"run_id": "deleted-run", "files": FILES}))
    status, body = replay.manifest()
    assert status == 409 and "another experiment" in body["error"]
    assert replay.generated == ["run-1"]


def test_a_missing_listed_file_is_made_again(replay):
    _, first = replay.manifest()
    (replay.output_root / first["slug"] / "topology.png").unlink()
    assert replay.manifest()[0] == 200
    assert replay.generated == ["run-1", "run-1"]


# --- /output/<slug>/<file>: only files the manifest lists, only inside the output root ---


def test_a_listed_figure_is_served_with_its_type(replay):
    _, manifest = replay.manifest()
    status, headers, body = replay.get(f"/output/{manifest['slug']}/topology.png")
    assert status == 200 and body == PNG
    assert headers["Content-Type"] == "image/png"
    assert headers["X-Content-Type-Options"] == "nosniff"
    status, headers, _ = replay.get(f"/output/{manifest['slug']}/summary.html")
    assert status == 200 and headers["Content-Type"].startswith("text/html")


def test_pdf_and_tex_are_served_as_downloads(replay):
    _, manifest = replay.manifest()
    for filename, kind in (("topology.pdf", "application/pdf"), ("summary.tex", "text/plain")):
        status, headers, _ = replay.get(f"/output/{manifest['slug']}/{filename}")
        assert status == 200 and headers["Content-Type"].startswith(kind)
        assert headers["Content-Disposition"] == f'attachment; filename="{filename}"'


def test_a_file_the_manifest_does_not_list_is_not_found(replay):
    _, manifest = replay.manifest()
    folder = replay.output_root / manifest["slug"]
    (folder / "snapshot-event-00001.png").write_bytes(PNG)
    assert replay.get(f"/output/{manifest['slug']}/snapshot-event-00001.png")[0] == 404
    assert replay.get(f"/output/{manifest['slug']}/manifest.json")[0] == 404


def test_a_folder_without_a_manifest_serves_nothing(replay):
    (replay.output_root / "loose").mkdir(parents=True)
    (replay.output_root / "loose" / "topology.png").write_bytes(PNG)
    assert replay.get("/output/loose/topology.png")[0] == 404


@pytest.mark.parametrize("path", [
    "/output/../experiments/library.sqlite",
    "/output/%2e%2e/experiments/library.sqlite",
    "/output/SLUG/..%2fmanifest.json",
    "/output/SLUG/%2e%2e",
    "/output//etc/passwd",
    "/output/%2fetc/passwd",
    "/output/SLUG/topology.png/extra",
    "/output/SLUG",
])
def test_traversal_and_malformed_paths_are_rejected(replay, path):
    _, manifest = replay.manifest()
    status, _, body = replay.get(path.replace("SLUG", manifest["slug"]))
    assert status == 400
    assert PNG not in body and b"SQLite" not in body


def test_a_listed_symlink_escaping_the_output_root_is_not_served(replay, tmp_path):
    _, manifest = replay.manifest()
    secret = tmp_path / "secret.png"
    secret.write_bytes(b"\x89PNG secret outside the output root")
    listed = replay.output_root / manifest["slug"] / "topology.png"
    listed.unlink()
    listed.symlink_to(secret)
    status, _, body = replay.get(f"/output/{manifest['slug']}/topology.png")
    assert status == 404 and b"secret" not in body


def test_a_symlinked_experiment_folder_outside_the_root_is_not_served(replay, tmp_path):
    _, manifest = replay.manifest()
    outside = tmp_path / "elsewhere"
    (replay.output_root / manifest["slug"]).rename(outside)
    (replay.output_root / manifest["slug"]).symlink_to(outside, target_is_directory=True)
    assert replay.get(f"/output/{manifest['slug']}/topology.png")[0] == 404


@pytest.mark.parametrize("corrupt", ["[]", "null", "{not json", '{"run_id": "run-1", "files": "x"}'])
def test_a_corrupt_manifest_is_refused_and_the_folder_left_as_it_is(replay, monkeypatch, corrupt):
    # Its owner cannot be checked, so the real generate refuses before writing anything.
    pytest.importorskip("matplotlib", reason="the real analysis.generate needs matplotlib")
    from analysis.output import generate

    _, first = replay.manifest()
    folder = replay.output_root / first["slug"]
    (folder / "manifest.json").write_text(corrupt)
    before = {path.name: path.read_bytes() for path in folder.iterdir()}
    monkeypatch.setattr(analysis, "generate", generate)

    status, body = replay.manifest()

    assert status == 503 and "manifest.json cannot be read" in body["error"]
    assert "delete the folder or fix the file" in body["error"]
    assert {path.name: path.read_bytes() for path in folder.iterdir()} == before
