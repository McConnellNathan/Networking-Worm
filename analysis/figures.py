"""The analysis figures, drawn with matplotlib only.

Each function returns a ``matplotlib.figure.Figure`` built without pyplot: there is
no global figure registry and no GUI backend, so nothing here needs a display and
nothing is left open between experiments. Saving picks the Agg (PNG) or PDF
renderer from the file format.
"""

import math

import numpy as np
from matplotlib.colors import BoundaryNorm, ListedColormap
from matplotlib.figure import Figure
from matplotlib.patches import Circle, Patch
from matplotlib.ticker import MaxNLocator

from analysis import growth, series
from containers.topologies import manager

HEALTH_COLOURS = {"healthy": "#2a9d8f", "infected": "#d1495b"}
OTHER_COLOUR = "#8d99ae"
ROUTER_COLOUR = "#495057"
BACKGROUND_COLOUR = "#457b9d"
INFECTION_COLOUR = HEALTH_COLOURS["infected"]
UNKNOWN_NETWORK = "unknown network"
# One colour, line style and marker per growth model, shared by every growth figure. The
# colours are a validated categorical set. Curves are told apart by line style as well, which
# keeps the closest pair (exponential, logistic) apart for colour-blind readers. Curves carry
# no markers; the markers are for scatter figures of per-model points (tickets 02 and 03).
MODEL_COLOURS = {"linear": "#2a78d6", "quadratic": "#c98500", "exponential": "#e87ba4",
                 "logistic": "#1baf7a"}
MODEL_LINESTYLES = {"linear": "-", "quadratic": "--", "exponential": "-.", "logistic": ":"}
MODEL_MARKERS = {"linear": "o", "quadratic": "s", "exponential": "^", "logistic": "D"}
MODEL_WIDTH = 2.0
# One colour per experiment in a comparison, in this fixed order: the validated categorical
# palette's eight light-surface slots. Eight is the most a comparison holds; the model's line
# style is the second encoding that keeps curves apart for colour-blind readers.
EXPERIMENT_COLOURS = ("#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6",
                      "#e34948")
OBSERVED_COLOUR = "#212529"  # measured data in ink, models in colour
LIMIT_COLOUR = "#6c757d"
CURVE_SAMPLES = 400
# A curve exceeds its limit only beyond float noise: an exact fit that reaches N is not tagged.
EXCEEDS_TOLERANCE = 1e-9
Y_CAP = 1.5  # the y-axis stops at 1.5 N; a curve beyond it is cut and marked
WINDOW_PAD = 0.075  # growth_models shows the infection window plus 7.5 % of it each side
MIN_WINDOW = 1.0  # seconds shown when every infection happened at the same moment


def _figure(width=6.4, height=4.0):
    return Figure(figsize=(width, height), layout="constrained")


def _layout_topology(history):
    """``(networks, routers, links)`` for the diagram.

    ``networks`` maps each network to its nodes; ``routers`` is
    ``[(name, [network, ...])]``; ``links`` is ``[(node, node)]``. Without a
    valid topology (``history.topology_problem`` says why) every node sits in one
    network and the links are the peers the history recorded.
    """
    nodes = series.all_nodes(history)
    topo = history.topology_config
    networks, routers, links = {}, [], []
    if topo is not None:
        for name in topo.get("networks", {}):
            networks[name] = []
        declared = topo.get("nodes", {})
        for name, node in declared.items():
            networks.setdefault(node.get("network", UNKNOWN_NETWORK), []).append(name)
        for name in nodes:
            if name not in declared:
                networks.setdefault(UNKNOWN_NETWORK, []).append(name)
        routers = [
            (router.get("name", "router"),
             [iface["network"] for iface in router.get("interfaces", []) if "network" in iface])
            for router in manager.get_routers(topo)
        ]
        links = manager.get_links(topo)  # validated with the rest of the topology
    else:
        networks[UNKNOWN_NETWORK] = list(nodes)
        seen = set()
        for _, frame in history.frames:
            for name, state in frame.items():
                for peer in state.get("peers") or []:
                    pair = frozenset((name, peer))
                    if len(pair) == 2 and pair not in seen:
                        seen.add(pair)
                        links.append(tuple(sorted(pair)))
    networks = {name: members for name, members in networks.items() if members}
    return networks, routers, links


def _positions(networks, routers):
    """Cluster centres on a circle wide enough to keep clusters apart; nodes round each centre.

    Returns ``(centres, sizes, positions, router_positions)``; ``sizes`` is each
    cluster's drawn radius.
    """
    sizes, rings = {}, {}
    for name, members in networks.items():
        rings[name] = 0.0 if len(members) == 1 else 0.8 + 0.25 * len(members)
        sizes[name] = rings[name] + 0.7
    count = len(networks)
    if count == 1:
        radius = 0.0
    else:
        # Neighbouring centres sit a chord apart; leave room for a router between them.
        widest = 2 * max(sizes.values()) + 2.0
        radius = max(3.0, widest / (2 * math.sin(math.pi / count)))
    centres, positions = {}, {}
    for index, name in enumerate(networks):
        angle = math.pi + 2 * math.pi * index / count
        cx, cy = radius * math.cos(angle), radius * math.sin(angle)
        centres[name] = (cx, cy)
        members = networks[name]
        for slot, node in enumerate(members):
            angle = math.pi / 2 + 2 * math.pi * slot / len(members)
            positions[node] = (cx + rings[name] * math.cos(angle),
                               cy + rings[name] * math.sin(angle))
    router_positions, used = {}, {}
    for name, attached in routers:
        points = [centres[network] for network in attached if network in centres]
        if not points:
            continue
        x = sum(point[0] for point in points) / len(points)
        y = sum(point[1] for point in points) / len(points)
        shift = used.get((round(x, 3), round(y, 3)), 0)
        used[(round(x, 3), round(y, 3))] = shift + 1
        router_positions[name] = (x, y - 0.8 * shift)
    return centres, sizes, positions, router_positions


def _edge_towards(centre, size, point):
    """The point on a cluster's circle that faces ``point``."""
    dx, dy = point[0] - centre[0], point[1] - centre[1]
    length = math.hypot(dx, dy) or 1.0
    return centre[0] + size * dx / length, centre[1] + size * dy / length


def _label_offset(centre, point):
    """Text offset and alignment that put a node's label outside its cluster."""
    dx, dy = point[0] - centre[0], point[1] - centre[1]
    if math.hypot(dx, dy) < 1e-9:
        return (0, -14), "center", "top"
    angle = math.atan2(dy, dx)
    ha = "left" if math.cos(angle) > 0.35 else "right" if math.cos(angle) < -0.35 else "center"
    va = "bottom" if math.sin(angle) > 0.35 else "top" if math.sin(angle) < -0.35 else "center"
    return (11 * math.cos(angle), 11 * math.sin(angle)), ha, va


def topology(history):
    """Nodes clustered by network, routers between the clusters, links as lines.

    Colour is each node's final health; initially infected nodes are outlined.
    """
    networks, routers, links = _layout_topology(history)
    centres, sizes, positions, router_positions = _positions(networks, routers)
    member_of = {node: network for network, members in networks.items() for node in members}
    figure = _figure(6.4 + 0.6 * len(networks), 4.4 + 0.6 * len(networks))
    axes = figure.add_subplot()
    for name, (cx, cy) in centres.items():
        axes.add_patch(Circle((cx, cy), sizes[name], facecolor="#f1f3f5", edgecolor="#ced4da"))
        # The centre is empty unless the network has a single node.
        middle = len(networks[name]) > 1
        axes.annotate(name, (cx, cy if middle else cy + sizes[name]), ha="center",
                      va="center" if middle else "bottom", fontsize=8, color="#495057",
                      style="italic")
    for name, attached in routers:
        if name not in router_positions:
            continue
        rx, ry = router_positions[name]
        for network in attached:
            if network in centres:
                ex, ey = _edge_towards(centres[network], sizes[network], (rx, ry))
                axes.plot([rx, ex], [ry, ey], color=ROUTER_COLOUR, linestyle="--", linewidth=1,
                          zorder=1)
    for first, second in links:
        if first in positions and second in positions:
            (x1, y1), (x2, y2) = positions[first], positions[second]
            axes.plot([x1, x2], [y1, y2], color="#adb5bd", linewidth=1.5, zorder=2)
    for name, (rx, ry) in router_positions.items():
        axes.scatter([rx], [ry], marker="s", s=180, color=ROUTER_COLOUR, zorder=3)
        axes.annotate(name, (rx, ry), textcoords="offset points", xytext=(0, -10), ha="center",
                      va="top", fontsize=7, color=ROUTER_COLOUR, zorder=5,
                      bbox={"boxstyle": "round,pad=0.15", "facecolor": "white", "edgecolor": "none"})
    initially = set(history.initially_infected)
    for name, (x, y) in positions.items():
        colour = HEALTH_COLOURS.get(history.final_health.get(name), OTHER_COLOUR)
        outlined = name in initially
        axes.scatter([x], [y], s=260, color=colour, zorder=4,
                     edgecolors="black" if outlined else "white",
                     linewidths=2.5 if outlined else 1.0)
        offset, ha, va = _label_offset(centres[member_of[name]], (x, y))
        axes.annotate(name, (x, y), textcoords="offset points", xytext=offset, ha=ha, va=va,
                      fontsize=7, zorder=5)
    axes.legend(
        handles=[
            Patch(color=HEALTH_COLOURS["healthy"], label="healthy at end"),
            Patch(color=HEALTH_COLOURS["infected"], label="infected at end"),
            Patch(facecolor="white", edgecolor="black", linewidth=2, label="initially infected"),
            Patch(color=ROUTER_COLOUR, label="router"),
        ],
        loc="upper left", bbox_to_anchor=(1.0, 1.0), fontsize=8, frameon=False,
    )
    axes.set_title(f"Topology: {history.topology or 'unknown'}")
    if history.topology_problem:
        figure.text(0.01, 0.01, f"Layout from recorded peers: {history.topology_problem}",
                    fontsize=7, color="#b02a37", wrap=True)
    axes.set_aspect("equal")
    axes.margins(0.15)
    axes.set_axis_off()
    return figure


def infection_curve(history):
    """Cumulative infected nodes over time, with the percentage on the right axis."""
    times, counts = series.infection_curve(history)
    total = history.node_count or 1
    figure = _figure()
    axes = figure.add_subplot()
    axes.step(times, counts, where="post", color=INFECTION_COLOUR, linewidth=2)
    axes.set_xlabel("Time since start (s)")
    axes.set_ylabel("Infected nodes")
    axes.set_ylim(0, max(1, history.node_count) * 1.05)
    axes.yaxis.set_major_locator(MaxNLocator(integer=True))
    axes.set_xlim(0, max(times[-1], 1.0))
    axes.grid(True, alpha=0.3)
    percent = axes.secondary_yaxis(
        "right", functions=(lambda n: 100.0 * n / total, lambda p: p * total / 100.0))
    percent.set_ylabel("Infected (%)")
    axes.set_title("Cumulative infections")
    return figure


def traffic(history):
    """Background and infection messages sent per time bin, side by side."""
    edges, background, infection = series.traffic(history)
    width = edges[1] - edges[0]
    starts = edges[:-1]
    figure = _figure()
    axes = figure.add_subplot()
    axes.bar([x + width * 0.05 for x in starts], background, width=width * 0.45, align="edge",
             color=BACKGROUND_COLOUR, label="background")
    axes.bar([x + width * 0.5 for x in starts], infection, width=width * 0.45, align="edge",
             color=INFECTION_COLOUR, label="infection")
    axes.set_xlabel("Time since start (s)")
    axes.set_ylabel(f"Messages sent per {width:g} s")
    axes.set_xlim(edges[0], edges[-1])
    axes.set_ylim(0, max([1, *background, *infection]) * 1.1)
    axes.yaxis.set_major_locator(MaxNLocator(integer=True))
    axes.grid(True, alpha=0.3)
    axes.legend(fontsize=8)
    axes.set_title("Message traffic")
    return figure


def infection_heatmap(history):
    """Each node's state (healthy, infected, offline), changing exactly when it did."""
    edges, nodes, rows = series.heatmap(history)
    figure = _figure(6.4, max(2.5, 1.2 + 0.3 * len(nodes)))
    axes = figure.add_subplot()
    by_value = {series.HEALTHY: HEALTH_COLOURS["healthy"], series.INFECTED: HEALTH_COLOURS["infected"],
                series.OFFLINE: OTHER_COLOUR}
    colours = ListedColormap([by_value[value] for value in sorted(by_value)])
    norm = BoundaryNorm([-0.5, 0.5, 1.5, 2.5], colours.N)
    rows_edges = [index - 0.5 for index in range(len(nodes) + 1)]
    if nodes:
        axes.pcolormesh(edges, rows_edges, rows, cmap=colours, norm=norm)
    axes.set_xlim(edges[0], edges[-1])
    axes.set_ylim(len(nodes) - 0.5, -0.5)
    axes.set_yticks(range(len(nodes)), nodes, fontsize=7)
    axes.set_xlabel("Time since start (s)")
    axes.legend(
        handles=[Patch(color=HEALTH_COLOURS["healthy"], label="healthy"),
                 Patch(color=HEALTH_COLOURS["infected"], label="infected"),
                 Patch(color=OTHER_COLOUR, label="offline / not joined")],
        loc="upper left", bbox_to_anchor=(1.0, 1.0), fontsize=8, frameon=False,
    )
    axes.set_title("Infection state by node")
    return figure


def _near(mask):
    """``mask`` widened by one sample each way, so split segments still meet."""
    wide = mask.copy()
    wide[1:] |= mask[:-1]
    wide[:-1] |= mask[1:]
    return wide


def _exceeds(y, limit):
    """Where ``y`` is above ``limit`` by more than float noise."""
    return y > limit * (1 + EXCEEDS_TOLERANCE)


def _plot_curve(axes, x, y, limit, cap, floor, colour, style, label, zorder):
    """A curve full up to ``limit``, faded above it in its own style, cut and marked at ``cap``/``floor``.

    Never clamped: the data run on past the axis. Returns ``(lowest y, highest drawn y)``.
    """
    above = _exceeds(y, limit)
    axes.plot(x, np.where(_near(~above), y, np.nan), color=colour, linestyle=style,
              linewidth=MODEL_WIDTH, label=label, zorder=zorder)
    if above.any():
        axes.plot(x, np.where(_near(above), y, np.nan), color=colour, linestyle=style,
                  linewidth=MODEL_WIDTH, alpha=0.4, zorder=zorder - 2)
    for side, edge, marker in ((y > cap, cap, "^"), (y < floor, floor, "v")):
        beyond = np.flatnonzero(side)
        if beyond.size:
            axes.plot([x[beyond[0]]], [edge], marker=marker, markersize=9, color=colour, alpha=0.6,
                      clip_on=False, zorder=6)
    return float(max(np.min(y), floor)), float(min(np.max(y), cap))


def _tagged(label, tags):
    return label + (f" — {', '.join(tags)}" if tags else "")


def _plot_model(axes, fit, x, y, nodes, cap, floor, best):
    """One fitted curve in its model's colour and style (see ``_plot_curve``); the limit is N."""
    tags = (["best fit"] if best else []) + (["exceeds N"] if np.any(_exceeds(y, nodes)) else [])
    return _plot_curve(axes, x, y, nodes, cap, floor, MODEL_COLOURS[fit.model], MODEL_LINESTYLES[fit.model],
                       _tagged(fit.label, tags), 5 if best else 4)


def _window(origin, taus, end):
    """``(left, right)`` seconds since the start: the infection window plus ``WINDOW_PAD`` each side.

    The window runs from the earliest seeded infection to the last first
    infection, never starting before 0 s, and is at least ``MIN_WINDOW`` wide
    (all infections at one moment). No infections at all show the whole
    experiment, ``0 … max(end, 1)``.
    """
    if origin is None:
        return 0.0, max(end, 1.0)
    first, last = origin + min(0.0, min(taus)), origin + max(taus)
    pad = WINDOW_PAD * (last - first) if last > first else MIN_WINDOW / 2
    left = max(0.0, first - pad)
    return left, max(last + pad, left + MIN_WINDOW)


def _crop_steps(times, counts, right):
    """The step curve up to ``right``, ending exactly there at the count it had reached."""
    kept = [index for index, moment in enumerate(times) if moment <= right]
    return [times[index] for index in kept] + [right], [counts[index] for index in kept] + [counts[kept[-1]]]


def growth_models(history):
    """The observed cumulative infections against the four fitted growth models, with residuals.

    The time axis shows the infection window, from the earliest seeded
    infection to the last first infection, plus a little padding. Each fit is
    drawn over that span in its model's colour and line style, all at one
    width; the best fit is drawn on top. Values above N are drawn faded, never
    clamped; the y-axis stops at 1.5 N. The legend names the models and their
    tags only (the growth model table holds the equations and adjusted R²). The
    lower panel shows observed − predicted at each first infection, per fitted
    model.
    """
    times, counts = series.infection_curve(history)
    taus, ks = series.growth_observations(history)
    fits = series.growth_fits(history)
    best = growth.best_model(fits)
    origin = series.growth_origin(history)
    nodes = history.node_count
    cap = Y_CAP * max(nodes, 1)
    left, right = _window(origin, taus, times[-1])
    times, counts = _crop_steps(times, counts, right)
    figure = _figure(9.0, 7.0)
    axes, residuals = figure.subplots(2, 1, sharex=True, height_ratios=[3, 1])
    residuals.axhline(0, color=OBSERVED_COLOUR, linewidth=0.8, zorder=3)
    [steps] = axes.step(times, counts, where="post", color=OBSERVED_COLOUR, linewidth=1.5,
                        label="observed first infections", zorder=3)
    [points] = axes.plot([origin + tau for tau in taus], ks, linestyle="none", marker="o",
                         markersize=5, color=OBSERVED_COLOUR, zorder=7)
    axes.axhline(nodes, color=LIMIT_COLOUR, linewidth=0.8, label=f"N = {nodes} nodes")
    floor = -0.5 * max(nodes, 1)  # a curve far below 0 is cut and marked too
    bottom, top, cut = 0.0, float(max(nodes, 1)), False
    spread = 0.0  # the largest residual, for a y-range symmetric round 0
    for model, fit in fits.items():
        if not fit.fitted:
            axes.plot([], [], color=MODEL_COLOURS[model], linestyle=MODEL_LINESTYLES[model],
                      linewidth=MODEL_WIDTH, alpha=0.4, label=f"{fit.label} — not fitted")
            continue
        grid = np.linspace(0.0, max(taus), CURVE_SAMPLES)
        y = fit.predict(grid)
        low, high = _plot_model(axes, fit, origin + grid, y, nodes, cap, floor, model == best)
        bottom = min(bottom, low)
        top = max(top, high)
        cut = cut or bool(np.any(y > cap))
        residual = np.asarray(ks) - fit.predict(taus)
        spread = max(spread, float(np.max(np.abs(residual))))
        residuals.plot([origin + tau for tau in taus], residual,
                       color=MODEL_COLOURS[model], linestyle=MODEL_LINESTYLES[model],
                       linewidth=MODEL_WIDTH, label=fit.label, zorder=5 if model == best else 4)
    if not any(fit.fitted for fit in fits.values()):
        axes.text(0.5, 0.55, "No growth model could be fitted (the growth model table says why)",
                  transform=axes.transAxes, ha="center", va="center", fontsize=9, color=LIMIT_COLOUR)
    axes.set_ylim(bottom * 1.05, cap if cut else min(top * 1.05, cap))
    axes.set_xlim(left, right)
    axes.xaxis.set_major_locator(MaxNLocator())
    axes.yaxis.set_major_locator(MaxNLocator(integer=True))
    axes.set_ylabel("Infected nodes")
    axes.grid(True, alpha=0.3)
    axes.set_title("Growth models")
    residuals.set_ylim(-(spread * 1.15 or 1.0), spread * 1.15 or 1.0)
    residuals.set_xlabel("Time since start (s)")
    residuals.set_ylabel("Residual (nodes)")
    residuals.grid(True, alpha=0.3)
    note = "τ = seconds since the earliest seeded infection"
    if origin is not None:
        note += f" (at {origin:.1f} s)"
    if cut:
        note += f"; ▲ marks a curve cut at {Y_CAP:g} N"
    if bottom <= floor:
        note += f"; ▼ marks a curve cut at {floor:g}"
    handles, labels = axes.get_legend_handles_labels()
    handles[labels.index(steps.get_label())] = (steps, points)  # the steps and their points
    legend = figure.legend(handles, labels, loc="outside lower center", ncols=3, fontsize=7,
                           frameon=False, title=note, title_fontsize=7)
    legend.get_title().set_color(LIMIT_COLOUR)
    return figure


def growth_comparison(histories):
    """Each experiment's best-fitting growth model on one chart, aligned at its seed.

    ``histories`` are drawn in the order given, each in its own colour from
    ``EXPERIMENT_COLOURS``; the line style is the model's, as in
    ``growth_models``. x is τ, seconds since that experiment's earliest seeded
    infection; y is % of that experiment's nodes. Each curve covers only its
    experiment's observed τ span, with its observed first infections as faint
    points behind it. The fits are each history's cached ones (``series.growth_fits``).
    An experiment with no fitted model is its points only ("— not fitted").
    As in ``growth_models``, a curve above 100 % is drawn faded there, never
    clamped, and tagged "exceeds N"; the y-axis stops at 150 % and a curve cut
    there is marked with ▲.
    """
    if len(histories) > len(EXPERIMENT_COLOURS):
        raise ValueError(f"at most {len(EXPERIMENT_COLOURS)} experiments fit one comparison chart")
    figure = _figure(9.0, 5.5)
    axes = figure.add_subplot()
    axes.axhline(100, color=LIMIT_COLOUR, linewidth=0.8, zorder=1)
    cap, floor = 100.0 * Y_CAP, -0.5 * 100.0  # as growth_models: 1.5 N and −0.5 N, in % of N
    bottom, top, cut, dipped = 0.0, 100.0, False, False
    for colour, history in zip(EXPERIMENT_COLOURS, histories):
        taus, ks = series.growth_observations(history)
        nodes = history.node_count
        fits = series.growth_fits(history)
        best = growth.best_model(fits)
        if taus and nodes:
            axes.plot(taus, [100.0 * k / nodes for k in ks], linestyle="none", marker="o", markersize=5,
                      color=colour, alpha=0.35, zorder=2)
        if best is None or not taus or not nodes:
            axes.plot([], [], color=colour, linewidth=MODEL_WIDTH, alpha=0.4,
                      label=f"{history.name} — not fitted")
            continue
        grid = np.linspace(min(taus), max(taus), CURVE_SAMPLES)
        y = 100.0 * fits[best].predict(grid) / nodes
        label = _tagged(f"{history.name} — {growth.LABELS[best]}", ["exceeds N"] if np.any(_exceeds(y, 100.0)) else [])
        low, high = _plot_curve(axes, grid, y, 100.0, cap, floor, colour, MODEL_LINESTYLES[best], label, 4)
        bottom, top = min(bottom, low), max(top, high)
        cut = cut or bool(np.any(y > cap))
        dipped = dipped or bool(np.any(y < floor))
    axes.set_ylim(bottom * 1.05, cap if cut else min(top * 1.05, cap))
    axes.set_xlim(left=min(0.0, axes.get_xlim()[0]))
    axes.set_xlabel("τ: seconds since the experiment's earliest seeded infection")
    axes.set_ylabel("Infected (% of the experiment's nodes)")
    axes.grid(True, alpha=0.3)
    axes.set_title("Best-fitting growth model per experiment")
    notes = ([f"▲ marks a curve cut at {cap:g} %"] if cut else []) + (
        [f"▼ marks a curve cut at {floor:g} %"] if dipped else [])
    legend = figure.legend(loc="outside lower center", ncols=2, fontsize=7, frameon=False,
                           title="; ".join(notes) or None, title_fontsize=7)
    legend.get_title().set_color(LIMIT_COLOUR)
    return figure


FIGURES = {
    "topology": topology,
    "infection_curve": infection_curve,
    "traffic": traffic,
    "infection_heatmap": infection_heatmap,
    "growth_models": growth_models,
}
