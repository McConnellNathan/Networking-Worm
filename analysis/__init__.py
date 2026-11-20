"""Per-experiment analysis output: LaTeX-ready graphs and tables from the library.

``load_experiment`` reads one experiment's recorded history (stdlib only).
``generate`` writes its analysis output to ``output/<slug of its name>/``; it
needs matplotlib (see the README's "Analysis output" section).
"""

from analysis.history import AnalysisError, ExperimentHistory, load_experiment
from analysis.output import generate

__all__ = ["AnalysisError", "ExperimentHistory", "generate", "load_experiment"]
