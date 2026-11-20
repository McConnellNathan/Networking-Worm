"""The summary and growth model tables as LaTeX (tabular + booktabs), JSON and HTML fragments.

Both JSON files share one shape, ``{"columns", "rows", "metrics"}``, so the UI
renders them alike. JSON is strict: an undefined number is ``null``, never NaN.
"""

import html
import json

from analysis import series

HEADER = ("Metric", "Value")
_LATEX_SPECIAL = {
    "\\": r"\textbackslash{}",
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "{": r"\{",
    "}": r"\}",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
    series.NOT_REACHED: "---",  # an em dash without needing a Unicode font
    "≥": r"$\geq$",
    "²": r"\textsuperscript{2}",
    "τ": r"$\tau$",
}
_EQUATION = series.GROWTH_COLUMNS.index("Equation")
_COMPARISON_EQUATION = series.COMPARISON_COLUMNS.index("Equation")


def latex_escape(text):
    """``text`` with every LaTeX special character made literal."""
    return "".join(_LATEX_SPECIAL.get(char, char) for char in str(text))


def _tex(comment, header, rows, columns, raw=()):
    """A booktabs ``tabular``; cells are escaped except the header and ``$...$`` math in ``raw`` columns."""
    lines = [
        f"% {comment}; needs \\usepackage{{booktabs}}",
        rf"\begin{{tabular}}{{{columns}}}",
        r"\toprule",
        " & ".join(header) + r" \\",
        r"\midrule",
    ]
    lines += [" & ".join(cell if index in raw and cell.startswith("$") else latex_escape(cell)
                         for index, cell in enumerate(row)) + r" \\" for row in rows]
    lines += [r"\bottomrule", r"\end{tabular}", ""]
    return "\n".join(lines)


def _json(columns, rows, metrics):
    return json.dumps({"columns": list(columns), "rows": [list(row) for row in rows],
                       "metrics": metrics}, indent=2, sort_keys=True, allow_nan=False) + "\n"


def _html(css_class, header, rows):
    """A ``<table>`` fragment; the first cell of each row is its heading; all HTML-escaped."""
    head = "".join(f"<th>{html.escape(cell)}</th>" for cell in header)
    body = "\n".join(
        f"    <tr><th scope=\"row\">{html.escape(label)}</th>"
        + "".join(f"<td>{html.escape(value)}</td>" for value in values) + "</tr>"
        for label, *values in rows
    )
    return (
        f"<table class=\"{css_class}\">\n"
        f"  <thead><tr>{head}</tr></thead>\n"
        f"  <tbody>\n{body}\n  </tbody>\n"
        "</table>\n"
    )


def summary_tex(history):
    """A ``tabular`` for ``\\input``; it needs ``\\usepackage{booktabs}``."""
    return _tex("Summary of experiment " + latex_escape(history.run_id),
                [latex_escape(cell) for cell in HEADER], series.summary_rows(history), "ll")


def summary_json(history):
    """The display rows for the UI, plus the raw numbers behind them."""
    return _json(HEADER, series.summary_rows(history), series.summary_metrics(history))


def summary_html(history):
    """A ``<table>`` fragment for the UI; every value is HTML-escaped."""
    return _html("analysis-summary", HEADER, series.summary_rows(history))


def growth_models_tex(history):
    """The growth model table as a ``tabular``; equations are LaTeX math."""
    return _tex("Growth models fitted to experiment " + latex_escape(history.run_id),
                [latex_escape(cell) for cell in series.GROWTH_COLUMNS],
                series.growth_rows(history, latex=True), "lllrr", raw=(_EQUATION,))


def growth_models_json(history):
    """The growth model rows for the UI, plus the raw fit numbers (``metrics``)."""
    metrics = series.growth_metrics(history)
    return _json(series.GROWTH_COLUMNS, series.growth_rows(history), metrics)


def growth_models_html(history):
    """The growth model table as a ``<table>`` fragment; every value is HTML-escaped."""
    return _html("analysis-growth-models", series.GROWTH_COLUMNS, series.growth_rows(history))


def comparison_tex(histories):
    """The comparison table as a ``tabular``, one row per experiment; equations are LaTeX math."""
    return _tex("Comparison of experiments " + latex_escape(", ".join(h.run_id for h in histories)),
                [latex_escape(cell) for cell in series.COMPARISON_COLUMNS],
                series.comparison_rows(histories, latex=True), "llrllrrr", raw=(_COMPARISON_EQUATION,))


def comparison_json(histories):
    """The comparison rows for the UI, plus each experiment's raw numbers (``metrics["experiments"]``)."""
    return _json(series.COMPARISON_COLUMNS, series.comparison_rows(histories),
                 {"experiments": series.comparison_metrics(histories)})


def comparison_html(histories):
    """The comparison table as a ``<table>`` fragment; every value is HTML-escaped."""
    return _html("comparison-table", series.COMPARISON_COLUMNS, series.comparison_rows(histories))
