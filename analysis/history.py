"""One experiment's recorded history, read from the library, and its metrics.

Stdlib only, so the history and its metrics load without matplotlib. The replay
logic (``ExperimentStore.timeline`` and ``frame``) and the health tracking
(``results.summarize``) are reused, never reimplemented.
"""

import math
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import experiment_library
import experiment_names
from containers.topologies import manager
from containment.host import results
from observer import ExperimentStore

# Events after which a node's drawn state can change (see ``ExperimentStore.frame``).
_STATE_EVENTS = ("state", "online", "join", "offline")


class AnalysisError(Exception):
    """The analysis output could not be made; the message says why."""


@contextmanager
def open_library(library):
    """An ``ExperimentStore`` on the library, held open for replay, closed on exit.

    Raises ``AnalysisError`` when the library file is missing or being cleared,
    before anything could create an empty one.
    """
    library = Path(library)
    if not library.is_file():
        raise AnalysisError(f"no library at {library}")
    try:
        with experiment_library.hold_shared(library.parent):
            store = ExperimentStore(library)
            try:
                yield store
            finally:
                store.close()
    except experiment_library.LibraryBusy as error:
        raise AnalysisError(f"cannot read the library: {error}") from error


def _end(started, ended, events):
    """When the experiment ended, or its last event if it never did."""
    return ended if ended is not None else max((event["at"] for event in events), default=started)


@dataclass(frozen=True)
class ExperimentHistory:
    """What was recorded for one experiment, plus the numbers derived from it.

    ``initial`` is the graph at the start and ``events`` the saved timeline,
    ordered by event ID. ``infections`` lists who infected whom in order, each
    ``{"node", "by", "at"}`` with ``at`` an absolute timestamp. ``final_health``
    maps every node to its last recorded health. ``frames`` is
    ``[(seconds since start, {node: state}), ...]``: the replayed graph at the
    start and after every event that changed a node's state.
    ``topology_config`` is the validated topology, or ``None`` with
    ``topology_problem`` saying why it could not be read.
    """

    run_id: str
    name: str
    topology: str | None
    topology_file: Path | None
    topology_config: dict | None
    topology_problem: str | None
    started: float
    ended: float | None
    status: str
    end_reason: str | None
    initial: dict
    events: list
    infections: list
    final_health: dict
    frames: list

    @property
    def initially_infected(self):
        """Nodes infected by no other node, as the experiment summary labels them.

        An initial infected node is infected by the observer's start command, so
        its infected state has no ``infected_by``.
        """
        return [infection["node"] for infection in self.infections if infection["by"] is None]

    @property
    def duration(self):
        """Seconds from the start to the end (or the last event, if it never ended)."""
        return max(0.0, _end(self.started, self.ended, self.events) - self.started)

    @property
    def node_count(self):
        return len(self.final_health)

    @property
    def final_infected(self):
        return sum(1 for health in self.final_health.values() if health == "infected")

    @property
    def final_infected_percent(self):
        return 100.0 * self.final_infected / self.node_count if self.node_count else 0.0

    def first_infections(self):
        """``[(seconds since start, node), ...]``: each node's first infection, in order."""
        seen, first = set(), []
        for infection in self.infections:
            if infection["node"] not in seen:
                seen.add(infection["node"])
                first.append((max(0.0, infection["at"] - self.started), infection["node"]))
        return first

    def time_to_infected(self, fraction):
        """Seconds from the start until ``fraction`` of the nodes had been infected.

        ``None`` when that many were never infected.
        """
        needed = math.ceil(fraction * self.node_count)
        first = self.first_infections()
        if needed <= 0 or needed > len(first):
            return None
        return first[needed - 1][0]


def _topology(topology):
    """``(file, validated config, problem)`` for the recorded topology name or path."""
    if not topology:
        return None, None, "the experiment recorded no topology"
    try:
        path = manager.find_topology_file(topology)
    except FileNotFoundError:
        return None, None, f"topology {topology!r} not found under containers/topologies/"
    try:
        return path, manager.load_topology(path), None
    except (OSError, ValueError) as error:  # tomllib.TOMLDecodeError is a ValueError
        return path, None, f"topology file {path} is invalid: {error}"


def _frames(store, run_id, timeline):
    """The replayed graph at the start and after each state change, as ``(seconds, nodes)``."""
    started = timeline["started"]
    moments = {0.0}
    moments.update(max(0.0, event["at"] - started)
                   for event in timeline["events"] if event["kind"] in _STATE_EVENTS)
    end = max(0.0, _end(started, timeline["ended"], timeline["events"]) - started)
    return [(moment, store.frame(run_id, at=started + moment))
            for moment in sorted(moment for moment in moments if moment <= end)]


def load_experiment(library, run_id):
    """Read experiment ``run_id``'s recorded history from the library file ``library``.

    Raises ``AnalysisError`` when the library is missing, being cleared or
    unreadable, or holds no such experiment. Nothing in the library is changed
    beyond what opening it for replay does.
    """
    with open_library(library) as store:
        try:
            timeline = store.timeline(run_id)
        except KeyError as error:
            raise AnalysisError(f"no experiment {run_id!r} in {library}") from error
        listed = next(run for run in store.runs() if run["id"] == run_id)
        frames = _frames(store, run_id, timeline)
        try:
            [summary] = results.summarize(library, [run_id])
        except results.ResultsError as error:
            raise AnalysisError(str(error)) from error
    topology = listed["topology"]
    topology_file, topology_config, topology_problem = _topology(topology)
    return ExperimentHistory(
        run_id=run_id,
        name=listed["name"] or experiment_names.default_name(topology, timeline["started"]),
        topology=topology,
        topology_file=topology_file,
        topology_config=topology_config,
        topology_problem=topology_problem,
        started=timeline["started"],
        ended=timeline["ended"],
        status=timeline["status"],
        end_reason=summary["reason"],
        initial=timeline["initial"],
        events=timeline["events"],
        infections=summary["infections"],
        final_health=summary["health"],
        frames=frames,
    )
