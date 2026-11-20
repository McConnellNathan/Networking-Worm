"""Plottable series and the summary table, derived from an ``ExperimentHistory``.

Stdlib only. Times are seconds since the experiment started.
"""

import math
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
    ]
