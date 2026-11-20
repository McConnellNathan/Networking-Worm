"""Compare two to eight experiments in ``<output root>/comparisons/<slug>/``.

The slug is built from the experiments' sorted name slugs, so the same
selection in any order gives the same folder. Renaming an experiment gives its
later comparisons new folders and leaves the old ones alone (ADR 0006).
"""

import dataclasses
import hashlib
from pathlib import Path

import experiment_names
from analysis import tables
from analysis.history import AnalysisError, load_experiment, open_library
from analysis.output import (ANALYSIS_VERSION, FIGURE_FORMATS, MANIFEST, load_figures, output_folder,
                             write_atomic, write_manifest)
from observer import load_analysis_manifest

COMPARISONS = experiment_names.COMPARISONS_FOLDER  # the folder under the output root
MIN_EXPERIMENTS, MAX_EXPERIMENTS = 2, 8
SEPARATOR = "--"  # never inside a name slug, which collapses every run of non-alphanumerics to "-"
MAX_SLUG = 80
HASH_LENGTH = 8
FIGURE = "growth_comparison"  # the chart's file stem
KIND = "comparison"  # the manifest's "kind", telling it from an experiment's
TABLES = {
    "comparison.tex": tables.comparison_tex,
    "comparison.json": tables.comparison_json,
    "comparison.html": tables.comparison_html,
}


class SelectionRejected(AnalysisError):
    """Not 2 to 8 different experiment IDs."""


class ComparisonFolderHeld(AnalysisError):
    """The comparison folder belongs to other experiments, or its owners cannot be checked."""


def comparison_slug(slugs):
    """The folder name for experiments whose name slugs are ``slugs``, in any order.

    ``a--b--c`` from the sorted slugs; when that is longer than ``MAX_SLUG``,
    its start plus a short hash of the whole.
    """
    joined = SEPARATOR.join(sorted(slugs))
    if len(joined) <= MAX_SLUG:
        return joined
    digest = hashlib.sha256(joined.encode("utf-8")).hexdigest()[:HASH_LENGTH]
    return f"{joined[:MAX_SLUG - HASH_LENGTH - 1].rstrip('-')}-{digest}"


def _check_selection(run_ids):
    run_ids = list(run_ids)
    if (not MIN_EXPERIMENTS <= len(run_ids) <= MAX_EXPERIMENTS
            or len(set(run_ids)) != len(run_ids)
            or not all(isinstance(run_id, str) for run_id in run_ids)):
        raise SelectionRejected(
            f"a comparison needs {MIN_EXPERIMENTS} to {MAX_EXPERIMENTS} different experiments; "
            f"{len(set(map(str, run_ids)))} chosen")
    return run_ids


def _check_comparisons_folder(library, output_root):
    """Refuse when ``comparisons/`` is, or would be, an experiment's own output folder."""
    with open_library(library) as store:
        holders = [run["name"] for run in store.runs()
                   if run["name"] and experiment_names.slugify(run["name"]) == COMPARISONS]
    if holders or (output_root / COMPARISONS / MANIFEST).exists():
        raise ComparisonFolderHeld(
            f"the output folder {output_root / COMPARISONS} belongs to an experiment"
            + (f" ({holders[0]!r}); rename it" if holders else "; move it")
            + " to make comparisons")


def compare(library, run_ids, output_root=None, force=False):
    """Write a comparison of experiments ``run_ids``; return its folder.

    The folder is ``output_root/comparisons/<slug>/`` (see ``comparison_slug``).
    It holds the ``growth_comparison`` chart as PDF and PNG, the comparison
    table (one row per experiment) as ``comparison.tex``/``.json``/``.html``, and a
    ``manifest.json`` naming each experiment's run ID and name and the
    ``ANALYSIS_VERSION``. A file already there is kept unless ``force``;
    a folder from another analysis version is all rewritten. Raises
    ``SelectionRejected`` for fewer than 2 or more than 8 different experiments,
    ``experiment_names.UnknownExperiment`` for an unknown ID,
    ``ComparisonFolderHeld`` for a folder whose manifest names other
    experiments or cannot be read (it is left as it is), and ``AnalysisError``
    when matplotlib is missing or the library cannot be read.
    """
    run_ids = _check_selection(run_ids)
    output_root = Path(output_root) if output_root is not None else experiment_names.default_output_root()
    with open_library(library) as store:
        known = {run["id"] for run in store.runs()}
    for run_id in run_ids:
        if run_id not in known:
            raise experiment_names.UnknownExperiment(run_id)
    _check_comparisons_folder(library, output_root)
    figures = load_figures()

    experiments = []
    for run_id in run_ids:
        name, folder = output_folder(library, run_id, output_root)
        experiments.append((folder.name, run_id, name))
    experiments.sort()
    folder = output_root / COMPARISONS / comparison_slug(slug for slug, _, _ in experiments)
    listed = [{"run_id": run_id, "name": name} for _, run_id, name in experiments]

    existing = load_analysis_manifest(folder)
    if existing is None and (folder / MANIFEST).exists():
        raise ComparisonFolderHeld(
            f"{folder / MANIFEST} cannot be read, so the experiments that own {folder} "
            "cannot be checked; delete the folder or fix the file")
    if existing is not None:
        held = existing.get("experiments")
        held_ids = {item.get("run_id") for item in held if isinstance(item, dict)} if isinstance(held, list) else None
        if held_ids != set(run_ids):
            raise ComparisonFolderHeld(
                f"the comparison folder {folder} holds another set of experiments' comparison "
                "(one whose experiment was since renamed or deleted); rename one of the chosen "
                "experiments, or move that folder out of output/comparisons/")
        if existing.get("analysis_version") != ANALYSIS_VERSION or held != listed:
            force = True  # older output, or names changed in case or punctuation only
    folder.mkdir(parents=True, exist_ok=True)

    figure_targets = [folder / f"{FIGURE}.{fmt}" for fmt in FIGURE_FORMATS]
    targets = figure_targets + [folder / filename for filename in TABLES]
    stale = [target for target in targets if force or not target.exists()]
    if stale:
        # Loaded once, so the chart and the table share each experiment's cached fits.
        histories = [dataclasses.replace(load_experiment(library, run_id), name=name)
                     for _, run_id, name in experiments]
        if any(target in figure_targets for target in stale):
            figure = figures.growth_comparison(histories)
        for target in stale:
            if target in figure_targets:
                write_atomic(target, lambda path, fmt=target.suffix[1:]: figure.savefig(
                    path, format=fmt, bbox_inches="tight", dpi=150))
            else:
                text = TABLES[target.name](histories)
                write_atomic(target, lambda path: path.write_text(text, encoding="utf-8"))

    write_manifest(folder, {"kind": KIND, "analysis_version": ANALYSIS_VERSION, "experiments": listed,
                            "files": [target.name for target in targets]}, force)
    return folder
