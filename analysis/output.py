"""Write one experiment's analysis output into ``<output root>/<slug of its name>/``."""

import dataclasses
import json
import os
import uuid
from pathlib import Path

import experiment_names
from analysis import tables
from analysis.history import AnalysisError, load_experiment, open_library
from observer import load_analysis_manifest

FIGURE_FORMATS = ("pdf", "png")  # PDF for LaTeX, PNG for the UI
TABLES = {
    "summary.tex": tables.summary_tex,
    "summary.json": tables.summary_json,
    "summary.html": tables.summary_html,
    "growth_models.tex": tables.growth_models_tex,
    "growth_models.json": tables.growth_models_json,
    "growth_models.html": tables.growth_models_html,
}
MANIFEST = "manifest.json"
INSTALL_HINT = "install it with: python3 -m pip install --user matplotlib"
# Raise when the output's files or their contents change, so older output is rewritten.
# 2: growth models (growth_models figure and table, best-fitting model in the summary).
# 3: the comparison table (comparison.tex/.json/.html) and faded, cut-marked comparison curves.
ANALYSIS_VERSION = 3


def is_current(manifest):
    """Whether ``manifest`` was written by this ``ANALYSIS_VERSION`` of the analysis."""
    return isinstance(manifest, dict) and manifest.get("analysis_version") == ANALYSIS_VERSION


def load_figures():
    """The figures module, or ``AnalysisError`` when matplotlib is not installed."""
    try:
        from analysis import figures
    except ImportError as error:
        # NumPy comes with matplotlib; the growth models need it too.
        if (error.name or "").split(".")[0] not in ("matplotlib", "numpy"):
            raise
        raise AnalysisError(f"matplotlib is not installed; {INSTALL_HINT}") from error
    return figures


def write_atomic(target, write):
    """Call ``write(path)`` on a hidden sibling, then rename it onto ``target``.

    A crash leaves the old file or no file, never half of one.
    """
    partial = target.with_name(f".{target.name}.{uuid.uuid4().hex}.partial")
    try:
        write(partial)
        os.replace(partial, target)
    finally:
        partial.unlink(missing_ok=True)


def output_folder(library, run_id, output_root):
    """``(name, folder)``; gives an unnamed experiment its default name first."""
    with open_library(library) as store:
        try:
            return store.output_folder(run_id, output_root)
        except (experiment_names.UnknownExperiment, experiment_names.NameRejected) as error:
            raise AnalysisError(f"no output folder for experiment {run_id!r}: {error}") from error


def write_manifest(folder, manifest, force=False):
    """Write ``manifest`` (a dict) as ``folder/manifest.json`` when ``force``, missing or changed."""
    text = json.dumps(manifest, indent=2) + "\n"
    target = folder / MANIFEST
    if force or not target.exists() or target.read_text(encoding="utf-8") != text:
        write_atomic(target, lambda path: path.write_text(text, encoding="utf-8"))


def generate(library, run_id, output_root=None, force=False):
    """Write experiment ``run_id``'s analysis output; return its folder.

    The folder is ``output_root/<slug of the experiment name>/`` (``output_root``
    defaults to ``./output``). Each figure is written as PDF and PNG, the summary
    table as ``.tex``, ``.json`` and ``.html``, and ``manifest.json`` lists them.
    A file that already exists is kept unless ``force``; output whose manifest
    is from an older (or no) ``ANALYSIS_VERSION`` is all rewritten, as if
    ``force``. Raises ``AnalysisError`` when matplotlib is missing, the
    experiment cannot be read, or the folder's manifest names another
    experiment or cannot be read (ADR 0006: that folder is kept as it is).
    """
    figures = load_figures()
    output_root = Path(output_root) if output_root is not None else experiment_names.default_output_root()
    history = load_experiment(library, run_id)
    name, folder = output_folder(library, run_id, output_root)
    history = dataclasses.replace(history, name=name)
    existing = load_analysis_manifest(folder)
    if existing is None and (folder / MANIFEST).exists():
        raise AnalysisError(
            f"{folder / MANIFEST} cannot be read, so the experiment that owns {folder} "
            "cannot be checked; delete the folder or fix the file")
    if existing is not None and existing.get("run_id") != run_id:
        raise AnalysisError(
            f"the output folder {folder} holds another experiment's analysis; "
            "rename this experiment to give it a folder of its own")
    if existing is not None and not is_current(existing):
        force = True  # older or unversioned output is not reused
    folder.mkdir(parents=True, exist_ok=True)

    files = []
    for stem, draw in figures.FIGURES.items():
        targets = [folder / f"{stem}.{fmt}" for fmt in FIGURE_FORMATS]
        files += [target.name for target in targets]
        stale = [target for target in targets if force or not target.exists()]
        if not stale:
            continue
        figure = draw(history)
        for target in stale:
            write_atomic(target, lambda path, fmt=target.suffix[1:]: figure.savefig(
                path, format=fmt, bbox_inches="tight", dpi=150))
    for filename, render in TABLES.items():
        target = folder / filename
        files.append(filename)
        if force or not target.exists():
            text = render(history)
            write_atomic(target, lambda path: path.write_text(text, encoding="utf-8"))

    write_manifest(folder, {"run_id": run_id, "name": name, "analysis_version": ANALYSIS_VERSION,
                            "files": files}, force)
    return folder
