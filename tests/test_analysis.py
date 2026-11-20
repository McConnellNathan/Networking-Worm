"""Per-experiment analysis output: metrics from the recorded history, then files.

The fixture library is written by the observer's own store at hand-picked times,
so every expected number below is worked out by hand from those times.
"""
import sqlite3

import pytest

STARTED = 1_000.0
HEALTHY = {"health": "healthy", "peers": [], "online": True}


def _infected(by=None, **extra):
    state = {**HEALTHY, "health": "infected", **extra}
    if by is not None:
        state["infected_by"] = by
    return state


def _set_started(library, run_id, started):
    with sqlite3.connect(library) as db:
        db.execute("UPDATE runs SET started=? WHERE id=?", (started, run_id))


def make_library(path):
    """Two experiments in one library.

    ``spread`` (segmented, 4 nodes): a is initially infected at +0 s, b at +2 s,
    c at +5 s, d at +10 s. Two background and two infection messages are sent;
    it ends all_infected and closes at +11 s.

    ``stalled`` (ring, 4 nodes): only a is infected; it ends by duration at +60 s
    with no background messages.
    """
    from observer import ExperimentStore

    store = ExperimentStore(path)
    nodes = {name: dict(HEALTHY) for name in ("node-a", "node-b", "node-c", "node-d")}
    participants = [(name, f"inst-{name}") for name in nodes]

    store.start(nodes, participants, run_id="spread", topology="segmented")
    _set_started(path, "spread", STARTED)
    record = store.record
    record("spread", "state", "node-a", _infected(), at=STARTED + 0.0)
    record("spread", "activity", "node-a",
           {"event": "sent", "kind": "background", "peer_id": "node-b", "text": "hi"},
           at=STARTED + 1.0)
    record("spread", "activity", "node-a",
           {"event": "sent", "kind": "infection", "peer_id": "node-b"}, at=STARTED + 1.5)
    record("spread", "activity", "node-b",
           {"event": "received", "kind": "infection", "peer_id": "node-a"}, at=STARTED + 1.6)
    record("spread", "state", "node-b", _infected("node-a"), at=STARTED + 2.0)
    record("spread", "activity", "node-c",
           {"event": "sent", "kind": "background", "peer_id": "node-d", "text": "yo"},
           at=STARTED + 3.0)
    record("spread", "activity", "node-b",
           {"event": "sent", "kind": "infection", "peer_id": "node-c"}, at=STARTED + 4.0)
    # A repeated infected state (new peers) is not a second infection.
    record("spread", "state", "node-a", _infected(peers=["node-b"]), at=STARTED + 4.5)
    record("spread", "state", "node-c", _infected("node-b"), at=STARTED + 5.0)
    record("spread", "state", "node-d", _infected("node-c"), at=STARTED + 10.0)
    record("spread", "ended", None, {"reason": "all_infected"}, at=STARTED + 10.5)
    store.end("spread", at=STARTED + 11.0)

    store.start(nodes, participants, run_id="stalled", topology="ring")
    _set_started(path, "stalled", STARTED + 100)
    record("stalled", "state", "node-a", _infected(), at=STARTED + 100.0)
    record("stalled", "offline", "node-d", {}, at=STARTED + 130.0)
    record("stalled", "ended", None, {"reason": "duration"}, at=STARTED + 160.0)
    store.end("stalled", at=STARTED + 160.0)
    store.rename("stalled", "Ring: stalled experiment", path.parent / "output")
    store.close()
    return path


@pytest.fixture
def library(tmp_path):
    return make_library(tmp_path / "experiments" / "library.sqlite")


# --- load_experiment ----------------------------------------------------------

def test_metrics_match_the_hand_computed_spread(library):
    from analysis import load_experiment

    history = load_experiment(library, "spread")

    assert history.node_count == 4
    assert history.time_to_infected(0.5) == pytest.approx(2.0)
    assert history.time_to_infected(1.0) == pytest.approx(10.0)
    assert history.final_infected == 4
    assert history.final_infected_percent == pytest.approx(100.0)


def test_unreached_thresholds_are_none_and_names_and_reasons_come_through(library):
    from analysis import load_experiment

    stalled = load_experiment(library, "stalled")
    spread = load_experiment(library, "spread")

    assert stalled.time_to_infected(0.5) is None
    assert stalled.time_to_infected(1.0) is None
    assert stalled.final_infected_percent == pytest.approx(25.0)
    assert stalled.end_reason == "duration"
    assert stalled.name == "Ring: stalled experiment"
    assert stalled.initially_infected == ["node-a"]
    assert spread.initially_infected == ["node-a"]
    assert spread.topology == "segmented"
    assert spread.topology_file.name == "topology.toml"
    assert spread.topology_file.parent.name == "segmented"


def test_an_unknown_experiment_or_missing_library_is_an_analysis_error(library, tmp_path):
    from analysis import AnalysisError, load_experiment

    with pytest.raises(AnalysisError, match="no experiment"):
        load_experiment(library, "nope")
    with pytest.raises(AnalysisError, match="no library"):
        load_experiment(tmp_path / "missing" / "library.sqlite", "spread")
    assert not (tmp_path / "missing").exists()


# --- generate -----------------------------------------------------------------

FIGURES = ("topology", "infection_curve", "traffic", "infection_heatmap")
EXPECTED_FILES = sorted(
    [f"{figure}.{ext}" for figure in FIGURES for ext in ("pdf", "png")]
    + ["summary.tex", "summary.json", "summary.html"]
)


@pytest.fixture
def mpl():
    """matplotlib on the headless Agg backend, or the test is skipped."""
    matplotlib = pytest.importorskip(
        "matplotlib",
        reason="matplotlib is not installed; analysis output needs it "
               "(python3 -m pip install --user matplotlib, see README)",
    )
    matplotlib.use("Agg")
    return matplotlib


def test_generate_writes_every_figure_table_and_a_manifest(library, tmp_path, mpl):
    import json
    from analysis import generate
    from experiment_names import slugify

    folder = generate(library, "stalled", output_root=tmp_path / "output")

    assert folder == tmp_path / "output" / slugify("Ring: stalled experiment")
    assert sorted(path.name for path in folder.iterdir()) == sorted(EXPECTED_FILES + ["manifest.json"])
    manifest = json.loads((folder / "manifest.json").read_text())
    assert manifest["run_id"] == "stalled"
    assert manifest["name"] == "Ring: stalled experiment"
    assert sorted(manifest["files"]) == EXPECTED_FILES
    for name in EXPECTED_FILES:
        assert (folder / name).stat().st_size > 0
    assert (folder / "topology.pdf").read_bytes().startswith(b"%PDF")
    assert (folder / "topology.png").read_bytes().startswith(b"\x89PNG\r\n\x1a\n")


def _mtimes(folder):
    return {path.name: path.stat().st_mtime_ns for path in folder.iterdir()}


def test_a_second_call_reuses_every_file_and_force_rewrites_them(library, tmp_path, mpl):
    import os
    from analysis import generate

    folder = generate(library, "spread", output_root=tmp_path / "output")
    old = 1_000_000_000_000_000_000  # a fixed past mtime, so any rewrite shows
    for path in folder.iterdir():
        os.utime(path, ns=(old, old))

    assert generate(library, "spread", output_root=tmp_path / "output") == folder
    assert set(_mtimes(folder).values()) == {old}

    generate(library, "spread", output_root=tmp_path / "output", force=True)
    assert all(mtime != old for mtime in _mtimes(folder).values())


def test_only_a_missing_file_is_regenerated(library, tmp_path, mpl):
    import os
    from analysis import generate

    folder = generate(library, "spread", output_root=tmp_path / "output")
    old = 1_000_000_000_000_000_000
    for path in folder.iterdir():
        os.utime(path, ns=(old, old))
    (folder / "traffic.png").unlink()

    generate(library, "spread", output_root=tmp_path / "output")

    changed = {name for name, mtime in _mtimes(folder).items() if mtime != old}
    assert changed == {"traffic.png"}
    assert not [path for path in folder.iterdir() if path.name.startswith(".")]


def test_the_latex_table_is_a_booktabs_tabular_whose_rows_match_its_header(library, tmp_path, mpl):
    from analysis import generate

    tex = (generate(library, "stalled", output_root=tmp_path / "output") / "summary.tex").read_text()
    lines = [line for line in tex.splitlines() if not line.startswith("%")]

    assert lines[0] == r"\begin{tabular}{ll}" and lines[-1] == r"\end{tabular}"
    assert [r"\toprule", r"\midrule", r"\bottomrule"] == [
        line for line in lines if line in (r"\toprule", r"\midrule", r"\bottomrule")]
    columns = len("ll")
    rows = [line for line in lines if line.endswith(r"\\")]
    assert rows[0] == r"Metric & Value \\"
    for row in rows:
        assert len(row.removesuffix(r"\\").split(" & ")) == columns, row
    assert r"Final infected (\%) & 25.0 \\" in rows
    assert r"Time to 50\% infected (s) & --- \\" in rows
    assert r"Experiment name & Ring: stalled experiment \\" in rows


def test_the_json_summary_carries_the_raw_metrics(library, tmp_path, mpl):
    import json
    from analysis import generate

    folder = generate(library, "spread", output_root=tmp_path / "output")
    summary = json.loads((folder / "summary.json").read_text())

    assert summary["metrics"]["time_to_50_percent"] == pytest.approx(2.0)
    assert summary["metrics"]["time_to_100_percent"] == pytest.approx(10.0)
    assert summary["metrics"]["final_infected_percent"] == pytest.approx(100.0)
    assert ["Time to 100% infected (s)", "10.0"] in summary["rows"]
    assert "<td>segmented</td>" in (folder / "summary.html").read_text()


def test_traffic_counts_sent_messages_and_is_empty_but_valid_without_any(library):
    from analysis import load_experiment
    from analysis.series import traffic

    edges, background, infection = traffic(load_experiment(library, "spread"))
    assert (sum(background), sum(infection)) == (2, 2)  # received reports are not counted twice
    assert len(edges) == len(background) + 1 == len(infection) + 1

    edges, background, infection = traffic(load_experiment(library, "stalled"))
    assert len(edges) >= 2 and set(background) == {0} and set(infection) == {0}


def test_without_matplotlib_generate_is_an_analysis_error_naming_the_fix(library, tmp_path, monkeypatch):
    import sys
    from analysis import AnalysisError, generate

    # Hide every loaded matplotlib module too, as on a host without it installed.
    for name in [name for name in sys.modules if name.split(".")[0] == "matplotlib"]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.setitem(sys.modules, "matplotlib", None)
    monkeypatch.delitem(sys.modules, "analysis.figures", raising=False)
    monkeypatch.delattr(sys.modules["analysis"], "figures", raising=False)

    with pytest.raises(AnalysisError, match=r"matplotlib is not installed; install it with: python3 -m pip install --user matplotlib$"):
        generate(library, "spread", output_root=tmp_path / "output")
    assert not (tmp_path / "output").exists()


def test_the_heatmap_changes_exactly_when_a_node_does(library):
    from analysis import load_experiment
    from analysis.series import HEALTHY, INFECTED, OFFLINE, heatmap

    edges, nodes, rows = heatmap(load_experiment(library, "stalled"))

    assert nodes == ["node-a", "node-b", "node-c", "node-d"]
    assert edges[0] == 0.0 and edges[-1] == pytest.approx(60.0)
    assert pytest.approx(30.0) in edges  # node-d went offline at +30 s
    split = edges.index(pytest.approx(30.0))
    assert set(rows[3][:split]) == {HEALTHY} and set(rows[3][split:]) == {OFFLINE}
    assert set(rows[0]) == {INFECTED}
    assert all(len(row) == len(edges) - 1 for row in rows)


def test_a_missing_topology_file_is_named_not_silently_replaced(library):
    from analysis import load_experiment

    with sqlite3.connect(library) as db:
        db.execute("UPDATE runs SET topology='since-deleted' WHERE id='stalled'")

    history = load_experiment(library, "stalled")

    assert history.topology_file is None and history.topology_config is None
    assert "since-deleted" in history.topology_problem
    assert load_experiment(library, "spread").topology_problem is None
    assert load_experiment(library, "spread").topology_config["topology"]["name"] == "segmented"
