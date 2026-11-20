"""Per-experiment analysis output: LaTeX-ready graphs and tables from the library.

``load_experiment`` reads one experiment's recorded history (stdlib only).
``generate`` writes its analysis output to ``output/<slug of its name>/``; it
needs matplotlib (see the README's "Analysis output" section). ``compare`` writes
a comparison of 2–8 experiments to ``output/comparisons/<slug>/``.
"""

from analysis.comparison import compare
from analysis.history import AnalysisError, ExperimentHistory, load_experiment
from analysis.output import ANALYSIS_VERSION, generate, is_current

__all__ = ["ANALYSIS_VERSION", "AnalysisError", "ExperimentHistory", "compare", "generate", "is_current",
           "load_experiment"]
