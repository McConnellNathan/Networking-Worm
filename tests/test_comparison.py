"""Experiment comparisons: each experiment's best-fitting growth model on one chart.

The fixture library is written by the observer's own store at hand-picked times
chosen so that one experiment grows exactly linearly and another exactly
quadratically; every expected point below is worked out by hand from them.
"""
import json
import math
import os
import sqlite3

import pytest

STARTED = 1_000.0
HEALTHY = {"health": "healthy", "peers": [], "online": True}
OLD = 1_000_000_000_000_000_000  # a fixed past mtime, so any rewrite shows


def _infected(by=None):
    state = {**HEALTHY, "health": "infected"}
    if by is not None:
        state["infected_by"] = by
    return state


def add_experiment(store, path, run_id, name, nodes, seed_at, taus):
    """``run_id`` with ``nodes`` nodes; the seed is infected at ``seed_at`` s, then one node at each τ after it."""
    names = [f"node-{index}" for index in range(nodes)]
    store.start({node: dict(HEALTHY) for node in names}, [(node, f"inst-{node}") for node in names],
                run_id=run_id, topology="ring")
    with sqlite3.connect(path) as db:
        db.execute("UPDATE runs SET started=? WHERE id=?", (STARTED, run_id))
    for index, tau in enumerate(taus):
        by = names[index - 1] if index else None
        store.record(run_id, "state", names[index], _infected(by), at=STARTED + seed_at + tau)
    store.end(run_id, at=STARTED + seed_at + max(taus) + 1.0)
    store.rename(run_id, name, path.parent.parent / "output")


def make_library(path):
    """Three experiments.

    ``linear`` ("Star line", 10 nodes): seeded at +3 s, then one infection a
    second for 4 s, so I(τ) = τ + 1 exactly and the best fit is linear.

    ``square`` ("Ring square", 5 nodes): infections at τ = √(k − 1), so
    I(τ) = τ² + 1 exactly and the best fit is quadratic.

    ``third`` ("Mesh third", 4 nodes): τ = 0, 2, 5, 10, so its infection gaps are 2, 3
    and 5 s and its average infection time 10/3 s.

    ``few`` ("Bus few", 6 nodes): τ = 0, 2, 3; three infections are too few for any
    growth model (the simplest needs 4). Gaps 2 and 1 s, average 1.5 s; 50 % infected.

    ``seed`` ("Lone seed", 3 nodes): only the seed was infected, so there is no
    infection gap and no average infection time; 33.3 % infected.
    """
    from observer import ExperimentStore

    store = ExperimentStore(path)
    add_experiment(store, path, "linear", "Star line", 10, 3.0, [0.0, 1.0, 2.0, 3.0, 4.0])
    add_experiment(store, path, "square", "Ring square", 5, 0.0, [math.sqrt(k - 1) for k in range(1, 6)])
    add_experiment(store, path, "third", "Mesh third", 4, 0.0, [0.0, 2.0, 5.0, 10.0])
    add_experiment(store, path, "few", "Bus few", 6, 0.0, [0.0, 2.0, 3.0])
    add_experiment(store, path, "seed", "Lone seed", 3, 0.0, [0.0])
    store.close()
    return path


@pytest.fixture
def library(tmp_path):
    return make_library(tmp_path / "experiments" / "library.sqlite")


@pytest.fixture
def output(tmp_path):
    return tmp_path / "output"


@pytest.fixture
def mpl():
    """matplotlib on the headless Agg backend, or the test is skipped."""
    matplotlib = pytest.importorskip("matplotlib", reason="comparisons need matplotlib (see README)")
    matplotlib.use("Agg")
    return matplotlib


def _mtimes(folder):
    return {path.name: path.stat().st_mtime_ns for path in folder.iterdir()}


def _age(folder):
    for path in folder.iterdir():
        os.utime(path, ns=(OLD, OLD))


# --- the comparison folder ----------------------------------------------------

def test_the_same_experiments_in_any_order_give_one_folder_named_from_their_sorted_names(library, output, mpl):
    from analysis import compare

    first = compare(library, ["linear", "square"], output_root=output)
    second = compare(library, ["square", "linear"], output_root=output)

    assert first == second == output / "comparisons" / "ring-square--star-line"


@pytest.mark.parametrize("run_ids", [[], ["linear"], [f"run-{n}" for n in range(9)], ["linear", "linear"]])
def test_fewer_than_two_or_more_than_eight_experiments_are_rejected(library, output, run_ids):
    from analysis import AnalysisError, compare

    with pytest.raises(AnalysisError, match="2 to 8 different experiments"):
        compare(library, run_ids, output_root=output)
    assert not output.exists()


def test_an_unknown_experiment_is_named_and_nothing_is_written(library, output):
    import experiment_names
    from analysis import compare

    with pytest.raises(experiment_names.UnknownExperiment):
        compare(library, ["linear", "nope"], output_root=output)
    assert not (output / "comparisons").exists()


def test_a_long_selection_is_shortened_with_a_hash_that_still_ignores_order(library, output, mpl):
    from analysis import compare
    from analysis.history import open_library

    with open_library(library) as store:
        store.rename("linear", "A very long experiment name " * 4, output)
        store.rename("square", "Another very long experiment name " * 3, output)

    folder = compare(library, ["linear", "square"], output_root=output)

    assert len(folder.name) <= 80
    assert folder.name.startswith("a-very-long-experiment-name-")
    assert folder == compare(library, ["square", "linear"], output_root=output)
    with open_library(library) as store:
        store.rename("square", "Another very long experiment name, renamed " * 2, output)
    assert compare(library, ["linear", "square"], output_root=output) != folder, "other names, other hash"
    assert folder.is_dir(), "a rename leaves the old comparison alone"


# --- files and manifest -------------------------------------------------------

def test_the_chart_is_written_as_png_and_pdf_and_listed_in_the_manifest(library, output, mpl):
    from analysis import ANALYSIS_VERSION, compare

    folder = compare(library, ["square", "linear"], output_root=output)

    assert sorted(path.name for path in folder.iterdir()) == [
        "comparison.html", "comparison.json", "comparison.tex",
        "growth_comparison.pdf", "growth_comparison.png", "manifest.json"]
    assert (folder / "growth_comparison.pdf").read_bytes().startswith(b"%PDF")
    assert (folder / "growth_comparison.png").read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    manifest = json.loads((folder / "manifest.json").read_text())
    assert manifest == {  # exactly these keys: no observation time
        "kind": "comparison",
        "analysis_version": ANALYSIS_VERSION,
        "experiments": [{"run_id": "square", "name": "Ring square"},
                        {"run_id": "linear", "name": "Star line"}],
        "files": ["growth_comparison.pdf", "growth_comparison.png",
                  "comparison.tex", "comparison.json", "comparison.html"],
    }


def test_a_second_comparison_reuses_the_folder_and_force_rewrites_it(library, output, mpl):
    from analysis import compare

    folder = compare(library, ["linear", "square"], output_root=output)
    _age(folder)

    compare(library, ["square", "linear"], output_root=output)
    assert set(_mtimes(folder).values()) == {OLD}

    compare(library, ["linear", "square"], output_root=output, force=True)
    assert all(mtime != OLD for mtime in _mtimes(folder).values())


def test_only_a_missing_file_is_written_again(library, output, mpl):
    from analysis import compare

    folder = compare(library, ["linear", "square"], output_root=output)
    _age(folder)
    (folder / "growth_comparison.pdf").unlink()

    compare(library, ["linear", "square"], output_root=output)

    assert {name for name, mtime in _mtimes(folder).items() if mtime != OLD} == {"growth_comparison.pdf"}
    assert not [path for path in folder.iterdir() if path.name.startswith(".")]


@pytest.mark.parametrize("version", [None, 1])
def test_a_comparison_from_another_analysis_version_is_regenerated(library, output, mpl, version):
    from analysis import compare

    folder = compare(library, ["linear", "square"], output_root=output)
    manifest = json.loads((folder / "manifest.json").read_text())
    if version is None:
        del manifest["analysis_version"]
    else:
        manifest["analysis_version"] = version
    (folder / "manifest.json").write_text(json.dumps(manifest))
    _age(folder)

    compare(library, ["linear", "square"], output_root=output)

    assert all(mtime != OLD for mtime in _mtimes(folder).values()), "every file is rewritten"


@pytest.mark.parametrize("held", [
    {"kind": "comparison", "analysis_version": 2, "files": ["growth_comparison.png"],
     "experiments": [{"run_id": "deleted-run", "name": "Star line"}, {"run_id": "square", "name": "Ring square"}]},
    "{not json",
])
def test_a_folder_held_by_other_experiments_is_refused_never_overwritten(library, output, mpl, held):
    from analysis import AnalysisError, compare

    folder = compare(library, ["linear", "square"], output_root=output)
    (folder / "manifest.json").write_text(held if isinstance(held, str) else json.dumps(held))
    (folder / "growth_comparison.png").write_bytes(b"another comparison's chart")
    before = {path.name: path.read_bytes() for path in folder.iterdir()}

    with pytest.raises(AnalysisError, match="another|cannot be read"):
        compare(library, ["linear", "square"], output_root=output, force=True)
    assert {path.name: path.read_bytes() for path in folder.iterdir()} == before


def test_an_experiment_folder_named_comparisons_is_never_written_into(library, output, mpl):
    from analysis import AnalysisError, compare

    with sqlite3.connect(library) as db:  # a name stored before "comparisons" was reserved
        db.execute("UPDATE experiment_names SET name='Comparisons' WHERE run_id='third'")

    with pytest.raises(AnalysisError, match="comparisons"):
        compare(library, ["linear", "square"], output_root=output)
    assert not (output / "comparisons").exists()


def test_comparing_reuses_each_experiments_fits(library, output, mpl, monkeypatch):
    from analysis import compare, growth

    calls = []
    fit = growth.fit_growth_models
    monkeypatch.setattr(growth, "fit_growth_models", lambda *a, **k: calls.append(1) or fit(*a, **k))

    compare(library, ["linear", "square", "third"], output_root=output)

    assert len(calls) == 3, "one set of fits per experiment, shared by the figure"


# --- the comparison table ----------------------------------------------------

COLUMNS = ["Experiment", "Topology", "Nodes", "Best-fitting model", "Equation", "Adjusted R²",
           "Final infected (%)", "Average infection time (s)"]


def _table(folder):
    return json.loads((folder / "comparison.json").read_text())


def test_the_table_has_one_row_per_experiment_with_its_best_fit_and_averages(library, output, mpl):
    from analysis import compare

    table = _table(compare(library, ["linear", "few", "third"], output_root=output))

    assert table["columns"] == COLUMNS
    rows = {row[0]: row for row in table["rows"]}
    assert [row[0] for row in table["rows"]] == ["Bus few", "Mesh third", "Star line"], \
        "in the order the chart draws them"
    # I = τ + 1 exactly: a = 1, b = 1, adjusted R² = 1; 5 of 10 nodes; gaps of 1 s.
    assert rows["Star line"] == ["Star line", "ring", "10", "Linear", "I = 1τ + 1", "1.0000", "50.0", "1.0"]
    # Too few infections: no model, so no equation or R², but the observed values still.
    assert rows["Bus few"] == ["Bus few", "ring", "6", "not fitted: needs ≥ 4 infections", "—", "—",
                               "50.0", "1.5"]
    # τ = 0, 2, 5, 10 against k = 1 … 4: Sxy = 16.5, Sxx = 56.75, so a = 0.2907 and b = 1.264;
    # SS_res = 5 − 16.5²/56.75 = 0.2026, R² = 0.9595, adjusted R² = 1 − 3 · 0.0405 = 0.8784.
    # Gaps 2, 3, 5 s average 3.3 s; all 4 nodes infected.
    assert rows["Mesh third"] == ["Mesh third", "ring", "4", "Linear", "I = 0.2907τ + 1.264", "0.8784",
                                  "100.0", "3.3"]


def test_the_tables_metrics_are_the_raw_numbers_with_null_where_undefined(library, output, mpl):
    from analysis import compare

    folder = compare(library, ["linear", "seed"], output_root=output)
    text = (folder / "comparison.json").read_text()

    assert "NaN" not in text and "Infinity" not in text
    lone, line = _table(folder)["metrics"]["experiments"]
    assert lone == {
        "run_id": "seed", "name": "Lone seed", "topology": "ring", "nodes": 3,
        "best_growth_model": None, "not_fitted_reason": "needs ≥ 4 infections", "equation": None,
        "parameters": None, "adj_r2": None, "final_infected_percent": pytest.approx(100 / 3),
        "average_infection_time": None,
    }
    assert line["best_growth_model"] == "linear" and line["not_fitted_reason"] is None
    assert line["equation"] == "I = 1τ + 1"
    assert line["parameters"] == {"a": pytest.approx(1.0), "b": pytest.approx(1.0)}
    assert line["adj_r2"] == pytest.approx(1.0)
    assert line["average_infection_time"] == pytest.approx(1.0)
    assert _table(folder)["rows"][0][-1] == "—", "no infection gap: not reached"


def test_the_table_is_written_as_latex_and_html_too(library, output, mpl):
    from analysis import compare

    folder = compare(library, ["linear", "few"], output_root=output)
    tex = (folder / "comparison.tex").read_text()
    page = (folder / "comparison.html").read_text()

    assert r"\begin{tabular}" in tex and r"\toprule" in tex
    assert r"Star line & ring & 10 & Linear & $I = 1\tau + 1$ & 1.0000 & 50.0 & 1.0 \\" in tex
    assert r"not fitted: needs $\geq$ 4 infections" in tex
    assert "Adjusted R\\textsuperscript{2}" in tex
    assert '<table class="comparison-table">' in page
    assert '<tr><th scope="row">Star line</th><td>ring</td><td>10</td><td>Linear</td>' in page


def test_output_from_ticket_01_without_the_table_is_regenerated(library, output, mpl):
    from analysis import compare

    folder = compare(library, ["linear", "square"], output_root=output)
    manifest = json.loads((folder / "manifest.json").read_text())
    manifest["analysis_version"] = 2  # ticket 01's version, which wrote the chart only
    manifest["files"] = ["growth_comparison.pdf", "growth_comparison.png"]
    (folder / "manifest.json").write_text(json.dumps(manifest))
    for name in ("comparison.tex", "comparison.json", "comparison.html"):
        (folder / name).unlink()

    compare(library, ["linear", "square"], output_root=output)

    assert (folder / "comparison.json").is_file()
    assert "comparison.json" in json.loads((folder / "manifest.json").read_text())["files"]


# --- the growth_comparison figure ---------------------------------------------

def _histories(library, *run_ids):
    from analysis import load_experiment

    return [load_experiment(library, run_id) for run_id in run_ids]


def _curves(axes):
    """``{legend label: Line2D}`` for the drawn best-fit curves (lines without markers)."""
    return {line.get_label(): line for line in axes.get_lines()
            if " — " in line.get_label() and line.get_marker() in ("None", "", None)}


def test_each_curve_is_the_experiments_best_model_in_tau_and_percent_of_its_nodes(library, mpl):
    from analysis import figures

    axes = figures.growth_comparison(_histories(library, "square", "linear")).axes[0]
    curves = _curves(axes)

    assert sorted(curves) == ["Ring square — Quadratic", "Star line — Linear"]
    line = curves["Star line — Linear"]
    x, y = line.get_xdata(), line.get_ydata()
    # I = τ + 1 of 10 nodes, from the seed at +3 s: 10 % at τ = 0, 50 % at τ = 4.
    assert (x[0], x[-1]) == (pytest.approx(0.0), pytest.approx(4.0)), "the observed τ span only"
    assert y[0] == pytest.approx(10.0) and y[-1] == pytest.approx(50.0)
    assert y == pytest.approx(10.0 * (x + 1.0))
    square = curves["Ring square — Quadratic"]
    x, y = square.get_xdata(), square.get_ydata()
    # I = τ² + 1 of 5 nodes, over τ = 0 … 2: 20 % at 0, 40 % at 1, 100 % at 2.
    assert (x[0], x[-1]) == (pytest.approx(0.0), pytest.approx(2.0))
    assert y == pytest.approx(20.0 * (x ** 2 + 1.0), abs=1e-6)


def test_tau_counts_from_the_earliest_seeded_infection_not_the_first_infection(library, mpl):
    import dataclasses
    from analysis import figures

    [linear] = _histories(library, "linear")
    # node-9 is infected (by a node outside the run) at +2 s, a second before the seed at +3 s.
    early = dataclasses.replace(linear, infections=[
        {"node": "node-9", "by": "elsewhere", "at": STARTED + 2.0},
        *linear.infections,
    ])
    [points] = [line for line in figures.growth_comparison([early]).axes[0].get_lines()
                if line.get_marker() == "o"]

    assert list(points.get_xdata()) == pytest.approx([-1.0, 0.0, 1.0, 2.0, 3.0, 4.0])


def test_colour_shows_the_experiment_and_line_style_the_model(library, mpl):
    from analysis import figures

    axes = figures.growth_comparison(_histories(library, "square", "linear")).axes[0]
    curves = _curves(axes)

    assert curves["Star line — Linear"].get_linestyle() == "-"
    assert curves["Ring square — Quadratic"].get_linestyle() == "--"
    colours = [curves["Ring square — Quadratic"].get_color(), curves["Star line — Linear"].get_color()]
    assert colours == list(figures.EXPERIMENT_COLOURS[:2]), "in the order given, one colour each"


def test_observed_first_infections_are_faint_points_in_the_experiments_colour(library, mpl):
    from analysis import figures

    axes = figures.growth_comparison(_histories(library, "linear", "square")).axes[0]
    points = [line for line in axes.get_lines() if line.get_marker() == "o"]

    assert len(points) == 2
    linear, square = points
    assert list(linear.get_xdata()) == pytest.approx([0.0, 1.0, 2.0, 3.0, 4.0])
    assert list(linear.get_ydata()) == pytest.approx([10.0, 20.0, 30.0, 40.0, 50.0])
    assert list(square.get_ydata()) == pytest.approx([20.0, 40.0, 60.0, 80.0, 100.0])
    assert linear.get_color() == figures.EXPERIMENT_COLOURS[0]
    assert square.get_color() == figures.EXPERIMENT_COLOURS[1]
    curves = _curves(axes)
    assert all(point.get_alpha() is not None and point.get_alpha() < 0.6 for point in points)
    assert all(point.get_zorder() < min(c.get_zorder() for c in curves.values()) for point in points), \
        "behind the curves"


def test_a_grey_line_marks_100_percent_and_the_axes_say_tau_and_percent(library, mpl):
    from analysis import figures

    figure = figures.growth_comparison(_histories(library, "linear", "square", "third"))
    axes = figure.axes[0]

    hundred = [line for line in axes.get_lines() if list(line.get_ydata()) == [100, 100]]
    assert len(hundred) == 1 and hundred[0].get_color() == figures.LIMIT_COLOUR
    assert "τ" in axes.get_xlabel() and "%" in axes.get_ylabel()
    labels = [text.get_text() for text in figure.legends[0].get_texts()]
    # Mesh third's linear fit, I ≈ 0.2907τ + 1.264, reaches 4.17 of its 4 nodes at τ = 10.
    assert labels == ["Star line — Linear", "Ring square — Quadratic",
                      f"Mesh third — {_best_label(library, 'third')} — exceeds N"]
    assert not [line for line in axes.get_lines() if len(line.get_xdata()) == 2
                and line.get_xdata()[0] == line.get_xdata()[1]], "no vertical observation-time line"


def _best_label(library, run_id):
    from analysis import growth, series

    [history] = _histories(library, run_id)
    return growth.LABELS[growth.best_model(series.growth_fits(history))]


def test_comparisons_are_offered_to_no_more_than_eight_colours(mpl):
    from analysis import figures

    assert len(figures.EXPERIMENT_COLOURS) == 8
    assert len(set(figures.EXPERIMENT_COLOURS)) == 8


def _shrunk(library, nodes):
    """"Star line" (I = τ + 1, 5 infections) said to have only ``nodes`` nodes, so its fit passes 100 %."""
    import dataclasses

    [linear] = _histories(library, "linear")
    kept = {f"node-{index}": "infected" for index in range(nodes)}
    return dataclasses.replace(linear, final_health=kept)


def test_an_experiment_with_no_fitted_model_is_faint_points_only(library, mpl):
    from analysis import figures

    figure = figures.growth_comparison(_histories(library, "few", "linear"))
    axes = figure.axes[0]

    labels = [text.get_text() for text in figure.legends[0].get_texts()]
    assert labels == ["Bus few — not fitted", "Star line — Linear"]
    few = [line for line in axes.get_lines() if line.get_color() == figures.EXPERIMENT_COLOURS[0]]
    drawn = [line for line in few if len(line.get_xdata())]
    assert len(drawn) == 1, "its points, and no curve"
    [points] = drawn
    assert points.get_marker() == "o" and points.get_alpha() < 0.6
    assert list(points.get_xdata()) == pytest.approx([0.0, 2.0, 3.0])
    assert list(points.get_ydata()) == pytest.approx([100 / 6, 200 / 6, 300 / 6])
    assert "Star line — Linear" in _curves(axes), "the others still draw normally"


def _segments(axes, colour):
    """The drawn curve pieces in ``colour``: lines with points but no markers."""
    return [line for line in axes.get_lines() if line.get_color() == colour
            and line.get_marker() in ("None", "", None) and len(line.get_xdata())]


def test_a_curve_above_100_percent_is_faded_there_and_tagged_never_clamped(library, mpl):
    import numpy as np
    from analysis import figures

    # 4 nodes: I = τ + 1 is 25 % at τ = 0, 100 % at τ = 3, 125 % at τ = 4.
    figure = figures.growth_comparison([_shrunk(library, 4)])
    axes = figure.axes[0]
    colour = figures.EXPERIMENT_COLOURS[0]

    labels = [text.get_text() for text in figure.legends[0].get_texts()]
    assert labels == ["Star line — Linear — exceeds N"]
    solid, faded = sorted(_segments(axes, colour), key=lambda line: line.get_alpha() or 1.0, reverse=True)
    assert solid.get_alpha() in (None, 1.0) and faded.get_alpha() < 0.6
    assert solid.get_linestyle() == faded.get_linestyle() == "-", "in the model's own line style"
    x, y = faded.get_xdata(), np.asarray(faded.get_ydata(), dtype=float)
    shown = ~np.isnan(y)
    assert np.nanmax(y) == pytest.approx(125.0), "not clamped to 100 %"
    assert y[shown] == pytest.approx(25.0 * (x[shown] + 1.0))
    assert np.all(y[shown] >= 100.0 - 25.0 * 4 / figures.CURVE_SAMPLES), "faded only above 100 %"
    assert np.nanmax(np.asarray(solid.get_ydata(), dtype=float)) <= 100.0 + 25.0 * 4 / figures.CURVE_SAMPLES
    assert axes.get_ylim()[1] == pytest.approx(125.0 * 1.05), "room for the whole curve below 150 %"
    assert not [line for line in axes.get_lines() if line.get_marker() == "^"], "nothing cut"


def test_a_curve_beyond_150_percent_is_cut_at_the_axis_and_marked(library, mpl):
    import numpy as np
    from analysis import figures

    # 2 nodes: I = τ + 1 is 150 % at τ = 2 and 250 % at τ = 4.
    figure = figures.growth_comparison([_shrunk(library, 2)])
    axes = figure.axes[0]

    assert axes.get_ylim()[1] == pytest.approx(150.0)
    faded = [line for line in _segments(axes, figures.EXPERIMENT_COLOURS[0]) if (line.get_alpha() or 1) < 0.6]
    assert np.nanmax(np.asarray(faded[0].get_ydata(), dtype=float)) == pytest.approx(250.0), \
        "the data run on past the axis, unclamped"
    [marker] = [line for line in axes.get_lines() if line.get_marker() == "^"]
    assert list(marker.get_ydata()) == [150.0]
    assert marker.get_xdata()[0] == pytest.approx(2.0, abs=4 / figures.CURVE_SAMPLES)
    assert "▲" in figure.legends[0].get_title().get_text()
