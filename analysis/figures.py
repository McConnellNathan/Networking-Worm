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
# One colour and marker per growth model, shared by every growth figure. The colours are
# a validated categorical set; the markers keep the closest pair apart for colour-blind readers.
MODEL_COLOURS = {"linear": "#2a78d6", "quadratic": "#c98500", "exponential": "#e87ba4",
                 "logistic": "#1baf7a"}
MODEL_MARKERS = {"linear": "o", "quadratic": "s", "exponential": "^", "logistic": "D"}
OBSERVED_COLOUR = "#212529"  # measured data in ink, models in colour
LIMIT_COLOUR = "#6c757d"
CURVE_SAMPLES = 400
Y_CAP = 1.5  # the y-axis stops at 1.5 N; a curve beyond it is cut and marked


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


def _plot_model(axes, fit, x, y, nodes, cap, floor, best):
    """One fitted curve: solid up to N, faded and dotted above it, cut and marked at ``cap``/``floor``.

    Returns ``(lowest y, highest drawn y)``.
    """
    colour, above = MODEL_COLOURS[fit.model], y > nodes
    label = f"{fit.label}: {fit.equation(latex=True)}, adj. $R^2$ = " + (
        "undefined" if fit.adj_r2 is None else f"{fit.adj_r2:.3f}")
    if best:
        label += "  [best fit]"
    if above.any():
        label += "  [exceeds N]"
    axes.plot(x, np.where(_near(~above), y, np.nan), color=colour, linewidth=3.2 if best else 1.6,
              marker=MODEL_MARKERS[fit.model], markersize=4, markevery=0.1, label=label, zorder=4)
    if above.any():
        axes.plot(x, np.where(_near(above), y, np.nan), color=colour, linewidth=1.4,
                  linestyle=":", alpha=0.45, zorder=2)
    for side, edge, marker in ((y > cap, cap, "^"), (y < floor, floor, "v")):
        beyond = np.flatnonzero(side)
        if beyond.size:
            axes.plot([x[beyond[0]]], [edge], marker=marker, markersize=9, color=colour, alpha=0.6,
                      clip_on=False, zorder=5)
    return float(max(np.min(y), floor)), float(min(np.max(y), cap))


def growth_models(history):
    """The observed cumulative infections against the four fitted growth models.

    Each fit is drawn over the observed span, from the earliest seeded
    infection to the last first infection; the best fit is thicker. Values above
    N are drawn faded and dotted, never clamped; the y-axis stops at 1.5 N.
    """
    times, counts = series.infection_curve(history)
    taus, _ = series.growth_observations(history)
    fits = series.growth_fits(history)
    best = growth.best_model(fits)
    origin = series.growth_origin(history)
    nodes = history.node_count
    cap = Y_CAP * max(nodes, 1)
    figure = _figure(7.2, 5.6)
    axes = figure.add_subplot()
    axes.step(times, counts, where="post", color=OBSERVED_COLOUR, linewidth=2,
              label="observed first infections", zorder=3)
    axes.axhline(nodes, color=LIMIT_COLOUR, linestyle="--", linewidth=1, label=f"N = {nodes} nodes")
    floor = -0.5 * max(nodes, 1)  # a curve far below 0 is cut and marked too
    bottom, top, cut = 0.0, float(max(nodes, 1)), False
    for model, fit in fits.items():
        if not fit.fitted:
            axes.plot([], [], color=MODEL_COLOURS[model], marker=MODEL_MARKERS[model], alpha=0.4,
                      linewidth=1, label=f"{fit.label}: not fitted ({fit.reason})")
            continue
        grid = np.linspace(0.0, max(taus), CURVE_SAMPLES)
        y = fit.predict(grid)
        low, high = _plot_model(axes, fit, origin + grid, y, nodes, cap, floor, model == best)
        bottom = min(bottom, low)
        top = max(top, high)
        cut = cut or bool(np.any(y > cap))
    if not any(fit.fitted for fit in fits.values()):
        axes.text(0.5, 0.55, "No growth model could be fitted (see the legend for why)",
                  transform=axes.transAxes, ha="center", va="center", fontsize=9, color=LIMIT_COLOUR)
    axes.set_ylim(bottom * 1.05, cap if cut else min(top * 1.05, cap))
    axes.set_xlim(0, max(times[-1], 1.0))
    axes.yaxis.set_major_locator(MaxNLocator(integer=True))
    axes.set_xlabel("Time since start (s)")
    axes.set_ylabel("Infected nodes")
    axes.grid(True, alpha=0.3)
    axes.set_title("Growth models")
    note = "τ = seconds since the earliest seeded infection"
    if origin is not None:
        note += f" (at {origin:.1f} s); logistic N fixed to the node count"
    if cut:
        note += f"; ▲ marks a curve cut at {Y_CAP:g} N"
    if bottom <= floor:
        note += f"; ▼ marks a curve cut at {floor:g}"
    legend = figure.legend(*axes.get_legend_handles_labels(), loc="outside lower center", fontsize=7,
                           frameon=False, title=note, title_fontsize=7)
    legend.get_title().set_color(LIMIT_COLOUR)
    return figure


FIGURES = {
    "topology": topology,
    "infection_curve": infection_curve,
    "traffic": traffic,
    "infection_heatmap": infection_heatmap,
    "growth_models": growth_models,
}
