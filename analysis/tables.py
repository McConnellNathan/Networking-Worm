"""The summary table as LaTeX (tabular + booktabs), JSON and an HTML fragment."""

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
}


def latex_escape(text):
    """``text`` with every LaTeX special character made literal."""
    return "".join(_LATEX_SPECIAL.get(char, char) for char in str(text))


def summary_tex(history):
    """A ``tabular`` for ``\\input``; it needs ``\\usepackage{booktabs}``."""
    lines = [
        "% Summary of experiment " + latex_escape(history.run_id) + "; needs \\usepackage{booktabs}",
        r"\begin{tabular}{ll}",
        r"\toprule",
        " & ".join(latex_escape(cell) for cell in HEADER) + r" \\",
        r"\midrule",
    ]
    lines += [f"{latex_escape(label)} & {latex_escape(value)} \\\\"
              for label, value in series.summary_rows(history)]
    lines += [r"\bottomrule", r"\end{tabular}", ""]
    return "\n".join(lines)


def summary_json(history):
    """The display rows for the UI, plus the raw numbers behind them."""
    return json.dumps({
        "columns": list(HEADER),
        "rows": [list(row) for row in series.summary_rows(history)],
        "metrics": series.summary_metrics(history),
    }, indent=2, sort_keys=True) + "\n"


def summary_html(history):
    """A ``<table>`` fragment for the UI; every value is HTML-escaped."""
    head = "".join(f"<th>{html.escape(cell)}</th>" for cell in HEADER)
    body = "\n".join(
        f"    <tr><th scope=\"row\">{html.escape(label)}</th><td>{html.escape(value)}</td></tr>"
        for label, value in series.summary_rows(history)
    )
    return (
        "<table class=\"analysis-summary\">\n"
        f"  <thead><tr>{head}</tr></thead>\n"
        f"  <tbody>\n{body}\n  </tbody>\n"
        "</table>\n"
    )
