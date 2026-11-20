"""The analysis figures, drawn with matplotlib only.

Each function returns a ``matplotlib.figure.Figure`` built without pyplot: there is
no global figure registry and no GUI backend, so nothing here needs a display and
nothing is left open between experiments. Saving picks the Agg (PNG) or PDF
renderer from the file format.
"""

import math

from matplotlib.colors import BoundaryNorm, ListedColormap
from matplotlib.figure import Figure
from matplotlib.patches import Circle, Patch
from matplotlib.ticker import MaxNLocator

from analysis import series
from containers.topologies import manager

HEALTH_COLOURS = {"healthy": "#2a9d8f", "infected": "#d1495b"}
OTHER_COLOUR = "#8d99ae"
ROUTER_COLOUR = "#495057"
BACKGROUND_COLOUR = "#457b9d"
INFECTION_COLOUR = HEALTH_COLOURS["infected"]
UNKNOWN_NETWORK = "unknown network"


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


FIGURES = {
    "topology": topology,
    "infection_curve": infection_curve,
    "traffic": traffic,
    "infection_heatmap": infection_heatmap,
}
