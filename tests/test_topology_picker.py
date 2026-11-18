"""The interactive topology picker, driven through injected input and output."""
from pathlib import Path

import pytest

from containers.topologies.manager import TopologyEntry
from containers.topologies.picker import NoTopologyChosen, TopologyAction, prompt_for_topology

TOPOLOGIES = [
    TopologyEntry("flat", "Baseline flat network", Path("/t/flat/topology.toml")),
    TopologyEntry("segmented", "Two networks and a router", Path("/t/segmented/topology.toml")),
]


def scripted(*answers):
    """A ``read`` that returns each answer in turn, then behaves like Ctrl-D."""
    remaining = list(answers)
    prompts = []

    def read(prompt):
        prompts.append(prompt)
        if not remaining:
            raise EOFError
        return remaining.pop(0)

    read.prompts = prompts
    return read


def test_lists_each_topology_by_number_and_returns_the_chosen_name():
    printed = []
    assert prompt_for_topology(TOPOLOGIES, read=scripted("2"), write=printed.append) == "segmented"
    menu = "\n".join(printed)
    assert "1) flat — Baseline flat network" in menu
    assert "2) segmented — Two networks and a router" in menu


@pytest.mark.parametrize("bad", ["", "zero", "0", "3", "-1", "1.5", "²"])
def test_invalid_input_re_prompts_until_a_listed_number_is_given(bad):
    printed = []
    read = scripted(bad, " 1 ")
    assert prompt_for_topology(TOPOLOGIES, read=read, write=printed.append) == "flat"
    assert len(read.prompts) == 2
    assert any("Enter a number from 1 to 2" in line for line in printed)


def test_end_of_input_chooses_nothing():
    with pytest.raises(NoTopologyChosen):
        prompt_for_topology(TOPOLOGIES, read=scripted(), write=lambda line: None)


def test_an_action_is_listed_after_the_topologies_and_its_result_is_the_choice():
    printed = []
    create = TopologyAction("Create a new topology", lambda: "/t/new/topology.toml")
    choice = prompt_for_topology(TOPOLOGIES, actions=[create], read=scripted("3"), write=printed.append)
    assert choice == "/t/new/topology.toml"
    assert "3) Create a new topology" in "\n".join(printed)


def test_with_nothing_to_choose_from_it_refuses_instead_of_prompting():
    read = scripted("1")
    with pytest.raises(NoTopologyChosen):
        prompt_for_topology([], read=read, write=lambda line: None)
    assert read.prompts == []
