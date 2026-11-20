"""Plottable series and the summary table, derived from an ``ExperimentHistory``.

Stdlib only at import: the growth models (``analysis.growth``) need NumPy and are
imported when first used. Times are seconds since the experiment started.
"""

import math
import weakref
from datetime import datetime

NOT_REACHED = "—"
# Traffic is counted in about this many bins, each at least one second wide.
TRAFFIC_BINS = 30
# Heatmap cell values.
HEALTHY, INFECTED, OFFLINE = 0, 1, 2


def infection_curve(history):
    """``(times, counts)``: the cumulative number of infected nodes, as steps.

    Starts at 0 s and ends at the experiment's end, so a step plot spans it all.
    """
    times, counts = [0.0], [0]
    for count, (moment, _) in enumerate(history.first_infections(), start=1):
        times.append(moment)
        counts.append(count)
    times.append(max(history.duration, times[-1]))
    counts.append(counts[-1])
    return times, counts


def traffic(history):
    """``(edges, background, infection)``: messages sent per time bin.

    ``edges`` has one more entry than each count list. A message counts once,
    when its sender reports it sent. All counts are 0 without such messages.
    """
    duration = history.duration
    width = max(1.0, duration / TRAFFIC_BINS)
    bins = max(1, math.ceil(duration / width))
    edges = [width * index for index in range(bins + 1)]
    counts = {"background": [0] * bins, "infection": [0] * bins}
    for event in history.events:
        data = event["data"] if event["kind"] == "activity" else {}
        if data.get("event") != "sent" or data.get("kind") not in counts:
            continue
        index = min(bins - 1, max(0, int((event["at"] - history.started) // width)))
        counts[data["kind"]][index] += 1
    return edges, counts["background"], counts["infection"]


def all_nodes(history):
    """Every node that appears in the history, sorted by name."""
    names = set(history.final_health)
    for _, nodes in history.frames:
        names.update(nodes)
    return sorted(names)


def heatmap(history):
    """``(edges, nodes, rows)``: each node's state between consecutive state changes.

    ``rows[i][j]`` is ``HEALTHY``, ``INFECTED`` or ``OFFLINE`` for ``nodes[i]`` from
    ``edges[j]`` to ``edges[j + 1]`` seconds; ``edges`` ends at the experiment's
    end. A node not yet seen counts as offline.
    """
    nodes = all_nodes(history)
    frames = history.frames
    edges = [moment for moment, _ in frames]
    edges.append(max(history.duration, edges[-1]))
    if edges[-1] == edges[-2]:  # the last change was at the very end: give it no width
        edges.pop()
        frames = frames[:-1] or frames
        if len(edges) == 1:
            edges.append(edges[0] + 1.0)
    rows = []
    for name in nodes:
        row = []
        for _, frame in frames:
            state = frame.get(name)
            if state is None:
                row.append(OFFLINE)
            elif state.get("health") == "infected":
                row.append(INFECTED)
            elif state.get("online") is False:
                row.append(OFFLINE)
            else:
                row.append(HEALTHY)
        rows.append(row)
    return edges, nodes, rows


def _clock(timestamp):
    """Local time with its zone, so a table made on another machine still reads right."""
    if timestamp is None:
        return NOT_REACHED
    return f"{datetime.fromtimestamp(timestamp).astimezone():%Y-%m-%d %H:%M:%S %Z}"


def _seconds(value):
    return NOT_REACHED if value is None else f"{value:.1f}"


def summary_metrics(history):
    """The summary's numbers, unformatted (``None`` where a threshold was not reached)."""
    return {
        "name": history.name,
        "run_id": history.run_id,
        "topology": history.topology,
        "nodes": history.node_count,
        "initially_infected": history.initially_infected,
        "final_infected": history.final_infected,
        "final_infected_percent": history.final_infected_percent,
        "started": history.started,
        "ended": history.ended,
        "duration": history.duration,
        "end_reason": history.end_reason,
        "time_to_50_percent": history.time_to_infected(0.5),
        "time_to_100_percent": history.time_to_infected(1.0),
        **growth_metrics(history),
    }


def summary_rows(history):
    """The summary table as ``[(label, value), ...]`` of display strings."""
    metrics = summary_metrics(history)
    return [
        ("Experiment name", metrics["name"]),
        ("Experiment ID", metrics["run_id"]),
        ("Topology", metrics["topology"] or "unknown"),
        ("Nodes", str(metrics["nodes"])),
        ("Initially infected", ", ".join(metrics["initially_infected"]) or "none"),
        ("Final infected", str(metrics["final_infected"])),
        ("Final infected (%)", f"{metrics['final_infected_percent']:.1f}"),
        ("Started", _clock(metrics["started"])),
        ("Ended", _clock(metrics["ended"])),
        ("Duration (s)", _seconds(metrics["duration"])),
        ("End reason", metrics["end_reason"] or "unknown"),
        ("Time to 50% infected (s)", _seconds(metrics["time_to_50_percent"])),
        ("Time to 100% infected (s)", _seconds(metrics["time_to_100_percent"])),
        ("Best-fitting growth model", _model_label(metrics["best_growth_model"])),
    ]


# --- growth models ------------------------------------------------------------

GROWTH_COLUMNS = ("Model", "Status", "Equation", "R²", "Adjusted R²")


def growth_observations(history):
    """``(taus, counts)``: one point per first infection, for fitting the growth models.

    ``taus`` are seconds since the earliest seeded infection (a node infected by
    the observer's start command), or since the first infection when no seed was
    recorded; ``counts`` are 1 … n. Unlike ``infection_curve`` there is no
    ``(0, 0)`` start point and no end-of-experiment padding.
    """
    first = history.first_infections()
    origin = growth_origin(history)
    return [moment - origin for moment, _ in first], list(range(1, len(first) + 1))


def growth_origin(history):
    """Seconds since the start of τ = 0 (the earliest seeded infection), or ``None``."""
    first = history.first_infections()
    seeds = set(history.initially_infected)
    seeded = [moment for moment, node in first if node in seeds]
    return min(seeded) if seeded else (first[0][0] if first else None)


# id(history) -> (weak reference to it, its fits). The history is frozen but holds lists, so it
# cannot be hashed; the weak reference proves the id still names the same object and drops the
# entry when the history is freed.
_FITS = {}


def growth_fits(history):
    """``{model: analysis.growth.Fit}`` for this experiment; needs NumPy.

    Fitted once per history object: the figure, the summary and the growth
    tables all reuse it. Treat the result as read-only.
    """
    key = id(history)
    entry = _FITS.get(key)
    if entry is not None and entry[0]() is history:
        return entry[1]
    from analysis import growth

    taus, counts = growth_observations(history)
    fits = growth.fit_growth_models(taus, counts, nodes=history.node_count)

    def forget(ref):
        if _FITS.get(key, (None,))[0] is ref:
            del _FITS[key]
    _FITS[key] = (weakref.ref(history, forget), fits)
    return fits


def growth_metrics(history):
    """``{"best_growth_model": name or None, "growth": {model: {...}}}`` for the summary."""
    from analysis import growth

    fits = growth_fits(history)
    return {"best_growth_model": growth.best_model(fits), "growth": growth.metrics(fits)}


def _model_label(model):
    from analysis import growth

    return NOT_REACHED if model is None else growth.LABELS[model]


def _ratio(value):
    return NOT_REACHED if value is None else f"{value:.4f}"


def growth_rows(history, latex=False):
    """The growth model table as display strings, one row per model, ``GROWTH_COLUMNS`` wide.

    With ``latex`` the equation is LaTeX math (``$...$``); every other cell is plain text.
    """
    from analysis import growth

    fits = growth_fits(history)
    best = growth.best_model(fits)
    rows = []
    for model, fit in fits.items():
        if not fit.fitted:
            status = f"{growth.NOT_FITTED}: {fit.reason}"
        else:
            status = growth.FITTED + (" (best fit)" if model == best else "")
        rows.append((fit.label, status, fit.equation(latex=latex) or NOT_REACHED,
                     _ratio(fit.r2), _ratio(fit.adj_r2)))
    return rows


# --- infection gaps and comparisons -------------------------------------------

def infection_gaps(history):
    """Seconds between consecutive first infections after the seeded infections.

    The first gap runs from the last seeded infection to the first propagated
    one; gaps between seeds, and the start-up delay before them, are left out.
    Simultaneous propagated infections give zero-length gaps. Empty without a
    seed or without a propagated infection.
    """
    first = history.first_infections()
    seeds = set(history.initially_infected)
    seeded = [moment for moment, node in first if node in seeds]
    propagated = [moment for moment, node in first if node not in seeds]
    if not seeded or not propagated:
        return []
    moments = [max(seeded), *propagated]
    return [later - earlier for earlier, later in zip(moments, moments[1:])]


def average_infection_time(history):
    """The mean infection gap in seconds, or ``None`` when there is no gap."""
    gaps = infection_gaps(history)
    return sum(gaps) / len(gaps) if gaps else None


COMPARISON_COLUMNS = ("Experiment", "Topology", "Nodes", "Best-fitting model", "Equation", "Adjusted R²",
                      "Final infected (%)", "Average infection time (s)")


def comparison_metrics(histories):
    """One dict of raw numbers per experiment, in order; ``None`` wherever undefined."""
    from analysis import growth

    experiments = []
    for history in histories:
        fits = growth_fits(history)
        best = growth.best_model(fits)
        fit = fits[best] if best else None
        raw = growth.metrics({best: fit})[best] if fit else {}  # finite numbers or None
        experiments.append({
            "run_id": history.run_id,
            "name": history.name,
            "topology": history.topology,
            "nodes": history.node_count,
            "best_growth_model": best,
            "not_fitted_reason": growth.no_fit_reason(fits),
            "equation": fit.equation() if fit else None,
            "parameters": raw.get("parameters"),
            "adj_r2": raw.get("adj_r2"),
            "final_infected_percent": history.final_infected_percent,
            "average_infection_time": average_infection_time(history),
        })
    return experiments


def comparison_rows(histories, latex=False):
    """The comparison table as display strings, one row per experiment, ``COMPARISON_COLUMNS`` wide.

    The equation is in nodes, as fitted; with ``latex`` it is LaTeX math (``$...$``).
    """
    from analysis import growth

    rows = []
    for history, metrics in zip(histories, comparison_metrics(histories)):
        best = metrics["best_growth_model"]
        if best is None:
            model, equation = f"{growth.NOT_FITTED}: {metrics['not_fitted_reason']}", NOT_REACHED
        else:
            model, equation = growth.LABELS[best], growth_fits(history)[best].equation(latex=latex)
        rows.append((metrics["name"] or history.run_id, metrics["topology"] or "unknown",
                     str(metrics["nodes"]), model, equation, _ratio(metrics["adj_r2"]),
                     f"{metrics['final_infected_percent']:.1f}",
                     _seconds(metrics["average_infection_time"])))
    return rows
