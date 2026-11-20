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

FIGURES = ("topology", "infection_curve", "traffic", "infection_heatmap", "growth_models")
TABLES = ("summary", "growth_models")
EXPECTED_FILES = sorted(
    [f"{figure}.{ext}" for figure in FIGURES for ext in ("pdf", "png")]
    + [f"{table}.{ext}" for table in TABLES for ext in ("tex", "json", "html")]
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
    assert manifest["analysis_version"] == 3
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


# --- growth models ------------------------------------------------------------

def test_the_infection_curve_series_is_unchanged(library):
    from analysis import load_experiment
    from analysis.series import infection_curve

    times, counts = infection_curve(load_experiment(library, "spread"))

    assert times == pytest.approx([0.0, 0.0, 2.0, 5.0, 10.0, 11.0])
    assert counts == [0, 1, 2, 3, 4, 4]


def test_growth_observations_are_first_infections_from_the_earliest_seed_without_padding(library):
    import dataclasses
    from analysis import load_experiment
    from analysis.series import growth_observations

    spread = load_experiment(library, "spread")
    assert growth_observations(spread) == ([0.0, 2.0, 5.0, 10.0], [1, 2, 3, 4])

    # Seeded at +3 s: τ counts from the seed, not from the start, and a later repeat is not a new point.
    late = dataclasses.replace(spread, infections=[
        {"node": "node-a", "by": None, "at": STARTED + 3.0},
        {"node": "node-b", "by": "node-a", "at": STARTED + 4.0},
        {"node": "node-a", "by": "node-b", "at": STARTED + 6.0},
        {"node": "node-c", "by": "node-b", "at": STARTED + 7.5},
    ])
    assert growth_observations(late) == ([0.0, 1.0, 4.5], [1, 2, 3])
    assert growth_observations(load_experiment(library, "stalled")) == ([0.0], [1])


def test_the_growth_table_and_metrics_hold_each_models_fit(library, tmp_path, mpl):
    import json
    from analysis import generate

    folder = generate(library, "spread", output_root=tmp_path / "output")
    table = json.loads((folder / "growth_models.json").read_text())
    summary = json.loads((folder / "summary.json").read_text())

    assert table["columns"] == ["Model", "Status", "Equation", "R²", "Adjusted R²"]
    assert [row[0] for row in table["rows"]] == ["Linear", "Quadratic", "Exponential", "Logistic (SI)"]
    quadratic = table["rows"][1]
    assert quadratic[1:] == ["not fitted: needs ≥ 5 infections", "—", "—", "—"]
    # Least squares by hand on (0, 1), (2, 2), (5, 3), (10, 4): Sxy = 16.5, Sxx = 56.75.
    linear = summary["metrics"]["growth"]["linear"]
    assert linear["status"] == "fitted" and linear["reason"] is None
    assert linear["parameters"]["a"] == pytest.approx(16.5 / 56.75)
    assert linear["parameters"]["b"] == pytest.approx(2.5 - 16.5 / 56.75 * 4.25)
    assert table["rows"][0][2].startswith("I = 0.2907τ + 1.264")
    assert summary["metrics"]["growth"]["quadratic"] == {
        "status": "not fitted", "reason": "needs ≥ 5 infections", "parameters": {},
        "r2": None, "adj_r2": None}
    best = summary["metrics"]["best_growth_model"]
    assert best in ("linear", "exponential", "logistic")
    assert ["Best-fitting growth model", table["rows"][
        ["linear", "quadratic", "exponential", "logistic"].index(best)][0]] in summary["rows"]
    assert "Logistic (SI)" in (folder / "growth_models.html").read_text()
    tex = (folder / "growth_models.tex").read_text()
    assert r"\begin{tabular}" in tex and r"$I = 0.2907\tau + 1.264$" in tex
    assert r"needs $\geq$ 5 infections" in tex


def test_an_experiment_with_too_few_infections_still_gets_every_file_and_null_metrics(library, tmp_path, mpl):
    import json
    from analysis import generate

    folder = generate(library, "stalled", output_root=tmp_path / "output")
    text = (folder / "summary.json").read_text()
    summary = json.loads(text)

    assert "NaN" not in text and "Infinity" not in text
    assert summary["metrics"]["best_growth_model"] is None
    assert ["Best-fitting growth model", "—"] in summary["rows"]
    assert all(entry["status"] == "not fitted" for entry in summary["metrics"]["growth"].values())
    assert (folder / "growth_models.png").read_bytes().startswith(b"\x89PNG\r\n\x1a\n")


@pytest.mark.parametrize("old_manifest", [
    {"run_id": "spread", "name": "x", "files": ["topology.png"]},  # before versions
    {"run_id": "spread", "name": "x", "files": ["topology.png"], "analysis_version": 1},
])
def test_output_from_an_older_analysis_version_is_fully_regenerated(library, tmp_path, mpl, old_manifest):
    import json
    import os
    from analysis import generate
    from analysis.output import is_current

    folder = generate(library, "spread", output_root=tmp_path / "output")
    (folder / "manifest.json").write_text(json.dumps(old_manifest))
    for name in ("growth_models.png", "growth_models.json"):
        (folder / name).unlink()  # as an old folder never had them
    old = 1_000_000_000_000_000_000
    for path in folder.iterdir():
        os.utime(path, ns=(old, old))
    assert not is_current(old_manifest)

    generate(library, "spread", output_root=tmp_path / "output")

    assert all(mtime != old for mtime in _mtimes(folder).values()), "every file is rewritten"
    manifest = json.loads((folder / "manifest.json").read_text())
    assert is_current(manifest) and sorted(manifest["files"]) == EXPECTED_FILES


def test_a_folder_holding_another_experiments_output_is_refused_not_regenerated(library, tmp_path, mpl):
    import json
    from analysis import AnalysisError, generate

    folder = generate(library, "spread", output_root=tmp_path / "output")
    (folder / "manifest.json").write_text(json.dumps({"run_id": "deleted-run", "files": ["topology.png"]}))
    (folder / "topology.png").write_bytes(b"the deleted experiment's figure")

    with pytest.raises(AnalysisError, match="another experiment"):
        generate(library, "spread", output_root=tmp_path / "output", force=True)
    assert (folder / "topology.png").read_bytes() == b"the deleted experiment's figure"


@pytest.mark.parametrize("corrupt", [
    "{not json",
    '["a list, not a manifest"]',
    '{"run_id": "spread"}',  # no files list: not shaped like a manifest
])
def test_a_folder_whose_manifest_cannot_be_read_is_refused_and_left_as_it_is(library, tmp_path, mpl, corrupt):
    from analysis import AnalysisError, generate

    folder = generate(library, "spread", output_root=tmp_path / "output")
    (folder / "manifest.json").write_text(corrupt)
    (folder / "growth_models.png").unlink()
    before = {path.name: path.read_bytes() for path in folder.iterdir()}

    with pytest.raises(AnalysisError, match="manifest.json cannot be read"):
        generate(library, "spread", output_root=tmp_path / "output", force=True)
    assert {path.name: path.read_bytes() for path in folder.iterdir()} == before


def test_generate_fits_the_growth_models_once(library, tmp_path, mpl, monkeypatch):
    from analysis import generate, growth

    calls = []
    fit = growth.fit_growth_models
    monkeypatch.setattr(growth, "fit_growth_models", lambda *args, **kwargs: calls.append(1) or fit(*args, **kwargs))

    generate(library, "spread", output_root=tmp_path / "output")
    assert len(calls) == 1, "the figure, summary and growth tables share one set of fits"

    generate(library, "spread", output_root=tmp_path / "output", force=True)
    assert len(calls) == 2, "a new generate (a new history) fits again"


# --- the growth_models figure -------------------------------------------------

def _late_spread(library):
    """``spread`` seeded at +100 s, last infected at +110 s, ending at +600 s: a long flat tail."""
    import dataclasses
    from analysis import load_experiment

    return dataclasses.replace(load_experiment(library, "spread"), ended=STARTED + 600.0, infections=[
        {"node": "node-a", "by": None, "at": STARTED + 100.0},
        {"node": "node-b", "by": "node-a", "at": STARTED + 102.0},
        {"node": "node-c", "by": "node-b", "at": STARTED + 105.0},
        {"node": "node-d", "by": "node-c", "at": STARTED + 110.0},
    ])


def test_the_growth_figure_is_cropped_to_the_infection_window_with_padding(library, mpl):
    from analysis import figures

    main = figures.growth_models(_late_spread(library)).axes[0]

    left, right = main.get_xlim()
    # 5–10 % of the 10 s window on each side; the flat tail to 600 s is dropped.
    assert 100 - 1.0 <= left <= 100 - 0.5
    assert 110 + 0.5 <= right <= 110 + 1.0
    step = main.get_lines()[0]
    assert max(step.get_xdata()) <= right, "the observed steps stop at the axis edge"


def test_one_moment_of_infection_or_none_still_gets_a_window_of_its_own(library, mpl):
    import dataclasses
    from analysis import figures, load_experiment

    stalled = load_experiment(library, "stalled")  # a single infection, at +0 s
    left, right = figures.growth_models(stalled).axes[0].get_xlim()
    assert (left, right) == (0.0, pytest.approx(1.0)), "never before the start, at least 1 s wide"

    nothing = dataclasses.replace(stalled, infections=[])
    assert figures.growth_models(nothing).axes[0].get_xlim() == (0.0, 60.0), "the whole experiment"


def _model_lines(axes):
    """``{legend label: Line2D}`` for the drawn growth-model curves."""
    from analysis import growth

    names = tuple(growth.LABELS.values())
    return {line.get_label(): line for line in axes.get_lines() if line.get_label().startswith(names)}


def test_the_growth_legend_names_each_model_and_its_tags_only(library, mpl):
    import re
    from analysis import figures

    figure = figures.growth_models(_late_spread(library))

    labels = [text.get_text() for text in figure.legends[0].get_texts()]
    assert labels[:2] == ["observed first infections", "N = 4 nodes"]
    model = re.compile(r"(Linear|Quadratic|Exponential|Logistic \(SI\))( — (best fit|not fitted|exceeds N)"
                       r"(, (best fit|exceeds N))?)?")
    assert all(model.fullmatch(label) for label in labels[2:]), labels
    assert "Quadratic — not fitted" in labels and "Logistic (SI) — not fitted" in labels  # n = 4 < 5
    assert sum("best fit" in label for label in labels) == 1


def test_each_model_has_its_own_line_style_and_one_width_with_the_best_fit_on_top(library, mpl):
    from analysis import figures

    main = figures.growth_models(_late_spread(library)).axes[0]
    lines = _model_lines(main)

    drawn = {label.split(" — ")[0]: line for label, line in lines.items() if line.get_xdata().size}
    assert {name: line.get_linestyle() for name, line in drawn.items()} == {"Linear": "-", "Exponential": "-."}
    assert len({line.get_linewidth() for line in drawn.values()}) == 1
    assert all(line.get_marker() in ("None", "", None) for line in lines.values()), "no markers on curves"
    best = next(line for label, line in lines.items() if "best fit" in label)
    assert all(best.get_zorder() > line.get_zorder() for line in drawn.values() if line is not best)
    points = [line for line in main.get_lines() if line.get_marker() == "o"]
    assert len(points) == 1 and list(points[0].get_xdata()) == [100.0, 102.0, 105.0, 110.0]
    assert list(points[0].get_ydata()) == [1, 2, 3, 4]


def test_a_residual_panel_shows_observed_minus_predicted_for_each_fitted_model(library, mpl):
    from analysis import figures

    figure = figures.growth_models(_late_spread(library))

    main, residuals = figure.axes[:2]
    assert residuals.get_ylabel() == "Residual (nodes)"
    assert residuals.get_xlim() == main.get_xlim(), "the panels share the time axis"
    lines = _model_lines(residuals)
    assert sorted(label.split(" — ")[0] for label in lines) == ["Exponential", "Linear"], "fitted only"
    linear = next(line for label, line in lines.items() if label.startswith("Linear"))
    # By hand, on τ = 0, 2, 5, 10: I = aτ + b with a = 16.5 / 56.75, b = 2.5 − 4.25a.
    a = 16.5 / 56.75
    b = 2.5 - 4.25 * a
    assert list(linear.get_xdata()) == [100.0, 102.0, 105.0, 110.0]
    assert linear.get_ydata() == pytest.approx([k - (a * tau + b) for tau, k in ((0, 1), (2, 2), (5, 3), (10, 4))])
    assert linear.get_linestyle() == "-" and linear.get_color() == figures.MODEL_COLOURS["linear"]
    assert any(list(line.get_ydata()) == [0, 0] for line in residuals.get_lines()), "a zero line"


def test_without_any_fit_the_residual_panel_keeps_only_its_zero_line(library, mpl):
    from analysis import figures, load_experiment

    figure = figures.growth_models(load_experiment(library, "stalled"))

    residuals = figure.axes[1]
    assert [list(line.get_ydata()) for line in residuals.get_lines()] == [[0, 0]]
    low, high = residuals.get_ylim()
    assert low < 0 < high, "the zero line is inside the panel"
