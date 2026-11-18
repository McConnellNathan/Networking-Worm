"""Choose a topology at a terminal prompt.

The menu lists every discovered topology by number, then any extra actions.
An action is how a choice that is not an existing folder joins the menu: the
topology wizard (#53) adds ``TopologyAction("Create a new topology", wizard)``,
whose callable returns the name or path of the topology it wrote.
"""

from typing import Callable, NamedTuple


class NoTopologyChosen(Exception):
    """Input ended, or there was nothing to choose from."""


class TopologyAction(NamedTuple):
    """A menu entry that produces a topology name or path when chosen."""

    label: str
    run: Callable[[], str]


def menu_lines(topologies, actions=()):
    """The numbered menu: topologies first (``name — description``), then actions."""
    lines = []
    for number, topology in enumerate(topologies, start=1):
        line = f"  {number}) {topology.name}"
        if topology.description:
            line += f" — {topology.description}"
        lines.append(line)
    for number, action in enumerate(actions, start=len(topologies) + 1):
        lines.append(f"  {number}) {action.label}")
    return lines


def prompt_for_topology(topologies, *, actions=(), read=input, write=print):
    """Print the menu and return the chosen topology name, or an action's result.

    Re-prompts until the answer is a listed number. Raises NoTopologyChosen
    when input ends (Ctrl-D) or there is nothing to list.
    """
    topologies, actions = list(topologies), list(actions)
    count = len(topologies) + len(actions)
    if count == 0:
        raise NoTopologyChosen("No topologies were found to choose from.")

    write("Choose a topology:")
    for line in menu_lines(topologies, actions):
        write(line)
    while True:
        try:
            answer = read(f"Topology [1-{count}]: ").strip()
        except EOFError as error:
            raise NoTopologyChosen("No topology was chosen.") from error
        if answer.isdecimal() and 1 <= int(answer) <= count:
            index = int(answer) - 1
            if index < len(topologies):
                return topologies[index].name
            return actions[index - len(topologies)].run()
        write(f"Enter a number from 1 to {count}.")
