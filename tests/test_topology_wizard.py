"""The topology wizard: pure helpers first, then the scripted prompt flow."""
import random
import tomllib
from ipaddress import ip_network
from pathlib import Path

import pytest

from containers.topologies import wizard
from containers.topologies.manager import generate_start_commands, link_is_routable, validate_topology
from containers.topologies.picker import NoTopologyChosen
from containers.topologies.wizard import NetworkPlan, RouterPlan, WizardAnswers

NAMES = ["a", "b", "c", "d"]


# --- Pure helpers ----------------------------------------------------------


def test_suggest_subnet_starts_at_10_0_1_and_skips_used_ranges():
    assert wizard.suggest_subnet([]) == ip_network("10.0.1.0/24")
    used = [ip_network("10.0.1.0/24"), ip_network("10.0.2.0/24")]
    assert wizard.suggest_subnet(used) == ip_network("10.0.3.0/24")
    assert wizard.suggest_subnet([ip_network("10.0.0.0/22")]) == ip_network("10.0.4.0/24")


def test_assign_addresses_puts_the_gateway_on_254_and_nodes_from_10():
    # .1 to .9 are left for router interfaces, as in the hand-written topologies.
    assert wizard.assign_addresses(ip_network("10.0.5.0/24"), 3) == (
        "10.0.5.254", ["10.0.5.10", "10.0.5.11", "10.0.5.12"],
    )
    assert wizard.assign_addresses(ip_network("10.1.0.0/16"), 2) == (
        "10.1.0.254", ["10.1.0.10", "10.1.0.11"],
    )


def test_assign_addresses_stops_below_the_observer_address():
    gateway, ips = wizard.assign_addresses(ip_network("10.0.5.0/24"), 240)
    assert ips[-1] == "10.0.5.249"
    for count in (241, 0):
        with pytest.raises(ValueError):
            wizard.assign_addresses(ip_network("10.0.5.0/24"), count)


def test_node_names_count_up_from_one():
    assert wizard.node_names("lab", 3) == ["lab-1", "lab-2", "lab-3"]


@pytest.mark.parametrize(("kind", "expected"), [
    ("chain", [["a", "b"], ["b", "c"], ["c", "d"]]),
    ("ring", [["a", "b"], ["b", "c"], ["c", "d"], ["d", "a"]]),
    ("star", [["a", "b"], ["a", "c"], ["a", "d"]]),
    ("mesh", [["a", "b"], ["a", "c"], ["a", "d"], ["b", "c"], ["b", "d"], ["c", "d"]]),
])
def test_each_preset_gives_its_exact_pairs(kind, expected):
    assert wizard.preset_links(NAMES, kind) == expected


def test_a_ring_of_two_is_one_link_and_one_node_has_none():
    assert wizard.preset_links(["a", "b"], "ring") == [["a", "b"]]
    for kind in ("chain", "ring", "star", "mesh"):
        assert wizard.preset_links(["a"], kind) == []


def test_random_links_are_stable_for_a_seed_and_stay_inside_the_names():
    links = wizard.preset_links(NAMES, "random", rng=random.Random(0), p=0.5)
    # Random(0) draws .844 .758 .421 .259 .511 .405 for the six pairs in order.
    assert links == [["a", "d"], ["b", "c"], ["c", "d"]]
    assert wizard.preset_links(NAMES, "random", rng=random.Random(1), p=0) == []
    assert len(wizard.preset_links(NAMES, "random", rng=random.Random(1), p=1)) == 6


def two_network_answers():
    return WizardAnswers(
        name="demo",
        description='Two "small" networks',
        networks=[
            NetworkPlan("office", "10.0.1.0/24", "office", 2, [["office-1", "office-2"]]),
            NetworkPlan("lab.net", "192.168.7.0/24", "lab.x", 3,
                        [["lab.x-1", "lab.x-2"], ["lab.x-2", "lab.x-3"]]),
        ],
        infection="flood",
        initial_infected=["office-1"],
        duration=45,
        background={"min_interval": 0.1, "max_interval": 0.4},
    )


def test_build_topology_writes_flat_style_node_blocks():
    data = wizard.build_topology(two_network_answers())
    assert data["nodes"]["lab.x-2"] == {
        "image": "experiment-node:latest",
        "network": "lab.net",
        "ip": "192.168.7.11",
        "hostname": "lab.x-2",
        "volumes": ["experiment-logs-lab.x-2:/var/log/experiment:Z"],
        "environment": {"NODE_NAME": "lab.x-2", "EXPERIMENT_ID": "demo"},
    }
    assert data["networks"]["office"] == {
        "subnet": "10.0.1.0/24", "gateway": "10.0.1.254", "internal": True,
    }
    assert data["topology"]["experiment_id"] == "demo"
    assert data["topology"]["links"] == [
        ["office-1", "office-2"], ["lab.x-1", "lab.x-2"], ["lab.x-2", "lab.x-3"],
    ]


def test_rendered_toml_round_trips_and_passes_validation():
    data = wizard.build_topology(two_network_answers())
    text = wizard.render_toml(data)
    assert text.startswith('# Topology: Two "small" networks\n')
    loaded = tomllib.loads(text)
    assert loaded == data
    validate_topology(loaded)
    assert all(net["internal"] is True for net in loaded["networks"].values())


# --- Routers ---------------------------------------------------------------


def chain_networks():
    """Four networks: A, B and C in a chain through two routers; D joins nothing."""
    networks = [
        NetworkPlan(name, f"10.0.{third}.0/24", name.lower(), 2,
                    [[f"{name.lower()}-1", f"{name.lower()}-2"]])
        for third, name in enumerate("ABCD", start=1)
    ]
    routers = [RouterPlan("r1", ["A", "B"], "allow"), RouterPlan("r2", ["B", "C"], "allow")]
    return networks, routers


def test_router_addresses_count_up_from_1_on_each_network():
    networks, routers = chain_networks()
    assert wizard.router_addresses(networks, routers) == {
        ("r1", "A"): "10.0.1.1", ("r1", "B"): "10.0.2.1",
        ("r2", "B"): "10.0.2.2", ("r2", "C"): "10.0.3.1",
    }


def test_a_tenth_router_on_one_network_does_not_fit_below_the_nodes():
    networks, _ = chain_networks()
    nine = [RouterPlan(f"r{n}", ["A", "B"], "allow") for n in range(1, 10)]
    assert wizard.router_addresses(networks, nine)[("r9", "A")] == "10.0.1.9"
    with pytest.raises(ValueError, match="routers"):
        wizard.router_addresses(networks, [*nine, RouterPlan("r10", ["A", "C"], "allow")])


def test_static_routes_point_each_network_at_its_first_router_towards_every_reachable_subnet():
    networks, routers = chain_networks()
    routes = wizard.static_routes(networks, routers, wizard.router_addresses(networks, routers))
    assert routes == {
        "A": ["10.0.2.0/24,10.0.1.1", "10.0.3.0/24,10.0.1.1"],
        "B": ["10.0.1.0/24,10.0.2.1", "10.0.3.0/24,10.0.2.2"],
        "C": ["10.0.1.0/24,10.0.3.1", "10.0.2.0/24,10.0.3.1"],
    }


def test_static_routes_ignore_the_firewall_mode():
    networks, _ = chain_networks()
    for mode in ("drop", "diode", "filter"):
        routers = [RouterPlan("r1", ["A", "B"], mode)]
        routes = wizard.static_routes(networks, routers, wizard.router_addresses(networks, routers))
        assert routes == {"A": ["10.0.2.0/24,10.0.1.1"], "B": ["10.0.1.0/24,10.0.2.1"]}


def routed_answers():
    networks, routers = chain_networks()
    routers[1] = RouterPlan("r2", ["B", "C"], "filter", [5000])
    return WizardAnswers(
        name="routed", description="Three routed networks", networks=networks,
        infection="flood", initial_infected=["a-1"], duration=30,
        routers=routers, cross_links=[["a-2", "b-1"], ["b-2", "c-1"], ["a-1", "c-2"]],
    )


def test_build_topology_writes_routers_routes_and_cross_links():
    data = wizard.build_topology(routed_answers())
    assert data["routers"]["r2"] == {
        "name": "r2",
        "image": "boundary-router:latest",
        "firewall_mode": "filter",
        "allowed_ports": [5000],
        "volumes": ["experiment-logs-r2:/var/log/experiment:Z"],
        "interfaces": [{"network": "B", "ip": "10.0.2.2"}, {"network": "C", "ip": "10.0.3.1"}],
        "routes": ["10.0.1.0/24,10.0.2.1"],
    }
    assert "allowed_ports" not in data["routers"]["r1"]
    assert data["networks"]["A"]["routes"] == ["10.0.2.0/24,10.0.1.1", "10.0.3.0/24,10.0.1.1"]
    assert "routes" not in data["networks"]["D"]
    assert data["topology"]["links"][-3:] == [["a-2", "b-1"], ["b-2", "c-1"], ["a-1", "c-2"]]


def test_without_routers_there_is_no_routers_section_or_routes():
    data = wizard.build_topology(two_network_answers())
    assert "routers" not in data
    assert all("routes" not in net for net in data["networks"].values())


def test_routed_toml_round_trips_validates_and_starts_the_routers():
    # Only links that cross one router: routers have no routes of their own yet.
    answers = routed_answers()
    answers.cross_links = [["a-2", "b-1"], ["b-2", "c-1"]]
    data = wizard.build_topology(answers)
    text = wizard.render_toml(data)
    assert '[routers.r1]' in text
    assert text.index("[networks.") < text.index("[routers.") < text.index("[nodes.")
    loaded = tomllib.loads(text)
    assert loaded == data
    validate_topology(loaded)
    assert link_is_routable(loaded, "b-2", "c-1")
    assert ["podman", "network", "connect", "--ip", "10.0.3.1", "C", "r2"] in (
        generate_start_commands(loaded))


def test_a_link_across_two_routers_gives_each_router_on_its_path_a_route_and_validates():
    data = wizard.build_topology(routed_answers())  # includes a-1 <-> c-2
    assert data["routers"]["r1"]["routes"] == ["10.0.3.0/24,10.0.2.2"]
    assert data["routers"]["r2"]["routes"] == ["10.0.1.0/24,10.0.2.1"]
    validate_topology(tomllib.loads(wizard.render_toml(data)))


def test_only_routers_a_link_crosses_beyond_their_networks_get_routes():
    # A -r1- B -r2- C -r3- D. A link a-1 <-> c-1 needs r1 and r2, never r3.
    answers = routed_answers()
    answers.routers.append(RouterPlan("r3", ["C", "D"], "allow"))
    answers.cross_links = [["a-1", "c-1"], ["c-2", "d-1"]]
    data = wizard.build_topology(answers)
    assert data["routers"]["r1"]["routes"] == ["10.0.3.0/24,10.0.2.2"]
    assert data["routers"]["r2"]["routes"] == ["10.0.1.0/24,10.0.2.1"]
    assert "routes" not in data["routers"]["r3"]
    validate_topology(tomllib.loads(wizard.render_toml(data)))


def test_links_across_at_most_one_router_write_no_router_routes():
    answers = routed_answers()
    answers.cross_links = [["a-2", "b-1"], ["b-2", "c-1"]]
    assert all("routes" not in router for router in wizard.build_topology(answers)["routers"].values())


def test_render_escapes_awkward_strings():
    data = wizard.build_topology(two_network_answers())
    data["topology"]["description"] = 'back\\slash "quote"\ttab\nnewline \x01 \x7f é'
    loaded = tomllib.loads(wizard.render_toml(data))
    assert loaded["topology"]["description"] == data["topology"]["description"]


def test_disabled_background_messages_render_as_enabled_false():
    answers = two_network_answers()
    answers.background = {"enabled": False}
    loaded = tomllib.loads(wizard.render_toml(wizard.build_topology(answers)))
    assert loaded["topology"]["background_messages"] == {"enabled": False}
    answers.background = None
    loaded = tomllib.loads(wizard.render_toml(wizard.build_topology(answers)))
    assert "background_messages" not in loaded["topology"]


def test_write_topology_refuses_an_existing_folder_unless_told_to_overwrite(tmp_path):
    folder = tmp_path / "demo"
    folder.mkdir()
    original = b"# hand written\n"
    (folder / "topology.toml").write_bytes(original)

    with pytest.raises(FileExistsError):
        wizard.write_topology(tmp_path, "demo", "new = 1\n")
    assert (folder / "topology.toml").read_bytes() == original

    path = wizard.write_topology(tmp_path, "demo", "new = 1\n", overwrite=True)
    assert path == folder / "topology.toml"
    assert path.read_text() == "new = 1\n"


def test_write_topology_creates_a_new_folder(tmp_path):
    path = wizard.write_topology(tmp_path, "fresh", "x = 1\n")
    assert path.read_text() == "x = 1\n"


# --- Prompt flow -------------------------------------------------------------

FIXTURE = Path(__file__).parent / "fixtures" / "wizard_expected.toml"

# One good run, keyed so a test can insert a bad answer before any prompt.
GOOD = [
    ("name", "wizard-demo"),
    ("description", 'Wizard "demo": an office and a lab'),
    ("networks", "2"),
    ("net1 name", "office"),
    ("net1 subnet", ""),  # take the suggested 10.0.1.0/24
    ("net1 count", "3"),
    ("net1 prefix", ""),  # take the network name
    ("net1 links", "ring"),
    ("net2 name", "lab"),
    ("net2 subnet", "192.168.50.0/24"),
    ("net2 count", "4"),
    ("net2 prefix", "lab"),
    ("net2 links", "random"),
    ("net2 p", "0.5"),
    ("routers", "1"),
    ("r1 name", ""),  # take router1
    ("r1 networks", ""),  # take both networks
    ("r1 mode", ""),  # take filter
    ("r1 ports", ""),  # take 8080,5000
    ("cross", "office-1 lab-1"),
    ("cross end", ""),
    ("duration", "90"),
    ("infection", "flood"),
    ("discovery", ""),  # take no
    ("initial", "office-1, lab-2"),
    ("background", "y"),
    ("min", "0.1"),
    ("max", "0.4"),
    ("write", ""),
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


def script(insert=None, swap=None):
    """The GOOD answers, with ``insert={key: bad}`` before a key or ``swap={key: [answers]}``."""
    answers = []
    for key, answer in GOOD:
        if insert and key in insert:
            answers.append(insert[key])
        answers.extend(swap[key] if swap and key in swap else [answer])
    return answers


def run(tmp_path, answers, printed=None):
    read = scripted(*answers)
    output = printed if printed is not None else []
    name = wizard.run_wizard(read=read, write=output.append, rng=random.Random(0), root=tmp_path)
    return name, read


def written(tmp_path, name="wizard-demo"):
    return (tmp_path / name / "topology.toml").read_text(encoding="utf-8")


def test_a_scripted_run_writes_the_expected_topology(tmp_path):
    name, _ = run(tmp_path, script())
    assert name == "wizard-demo"
    text = written(tmp_path)
    assert text == FIXTURE.read_text(encoding="utf-8")
    validate_topology(tomllib.loads(text))


@pytest.mark.parametrize("refusal", ["n", "", "maybe"])
def test_an_existing_folder_is_kept_when_overwrite_is_refused(tmp_path, refusal):
    taken = tmp_path / "taken"
    taken.mkdir()
    (taken / "topology.toml").write_bytes(b"# keep me\n")
    name, read = run(tmp_path, ["taken", refusal, *script()])
    assert name == "wizard-demo"
    assert "overwrite? [y/N]" in read.prompts[1]
    assert read.prompts[2] == read.prompts[0]
    assert (taken / "topology.toml").read_bytes() == b"# keep me\n"
    assert written(tmp_path) == FIXTURE.read_text(encoding="utf-8")


def test_an_existing_folder_is_replaced_when_overwrite_is_confirmed(tmp_path):
    folder = tmp_path / "wizard-demo"
    folder.mkdir()
    (folder / "topology.toml").write_bytes(b"# old\n")
    answers = script()
    run(tmp_path, [answers[0], "y", *answers[1:]])
    assert written(tmp_path) == FIXTURE.read_text(encoding="utf-8")


@pytest.mark.parametrize(("key", "bad"), [
    ("name", "bad name"),
    ("name", ""),
    ("networks", "0"),
    ("net2 name", "office"),
    ("net2 subnet", "10.0.0.0/16"),  # overlaps office's 10.0.1.0/24
    ("net2 subnet", "192.168.50.0/25"),
    ("net2 subnet", "8.8.8.0/24"),
    ("net2 subnet", "not-a-subnet"),
    ("net1 count", "241"),
    ("net1 count", "0"),
    ("net1 count", "three"),
    ("net1 prefix", "observer"),
    ("net1 prefix", "bad prefix"),
    ("net2 prefix", "office"),  # office-1.. already exist on the first network
    ("net1 links", "hub"),
    ("net2 p", "1.5"),
    ("routers", "-1"),
    ("routers", "lots"),
    ("routers", "10"),  # at most 9 routers fit on two networks
    ("r1 name", "office-1"),  # a node already has this name
    ("r1 name", "observer"),
    ("r1 name", "bad name"),
    ("r1 networks", "office"),
    ("r1 networks", "office, office"),
    ("r1 networks", "office, ghost"),
    ("r1 mode", "open"),
    ("r1 ports", "70000"),
    ("r1 ports", "http"),
    ("cross", "office-1 office-2"),  # both on one network
    ("cross", "office-1 ghost"),
    ("cross", "office-1"),
    ("cross end", "lab-1 office-1"),  # already linked
    ("duration", "0"),
    ("duration", "soon"),
    ("max", "0.05"),  # below min 0.1
    ("min", "-1"),
    ("infection", "bogus"),
    ("initial", "office-1, ghost"),
    ("initial", " , "),
    ("discovery", "maybe"),
    ("background", "maybe"),
])
def test_a_bad_answer_is_asked_again(tmp_path, key, bad):
    printed = []
    _, read = run(tmp_path, script(insert={key: bad}), printed)
    index = [k for k, _ in GOOD].index(key)
    assert read.prompts[index] == read.prompts[index + 1]
    assert len(read.prompts) == len(GOOD) + 1
    assert written(tmp_path) == FIXTURE.read_text(encoding="utf-8")


def test_manual_links_accept_only_new_pairs_on_the_same_network(tmp_path):
    printed = []
    manual = ["manual", "office-1 lab-1", "lab-1 lab-1", "lab-1 lab-2", "lab-2, lab-1",
              "lab-3 lab-4", ""]
    run(tmp_path, script(swap={"net2 links": manual, "net2 p": []}), printed)
    links = tomllib.loads(written(tmp_path))["topology"]["links"]
    assert [link for link in links if link[0].startswith("lab")] == [
        ["lab-1", "lab-2"], ["lab-3", "lab-4"],
    ]
    output = "\n".join(printed)
    assert "lab-1, lab-2, lab-3, lab-4" in output
    assert "office-1" in output and "not a node on 'lab'" in output


def test_full_mesh_may_be_typed_as_named_in_the_menu(tmp_path):
    run(tmp_path, script(swap={"net2 links": ["full mesh"], "net2 p": []}))
    links = tomllib.loads(written(tmp_path))["topology"]["links"]
    assert len([link for link in links if link[0].startswith("lab")]) == 6


def test_a_cross_link_a_drop_router_blocks_is_asked_again(tmp_path):
    printed = []
    run(tmp_path, script(swap={"r1 mode": ["drop"], "r1 ports": [],
                               "cross": ["office-1 lab-1"], "cross end": [""]}), printed)
    data = tomllib.loads(written(tmp_path))
    assert data["routers"]["router1"]["firewall_mode"] == "drop"
    assert ["office-1", "lab-1"] not in data["topology"]["links"]
    assert "not routable" in "\n".join(printed)


def test_a_diode_router_crosses_from_its_first_listed_network(tmp_path):
    printed = []
    run(tmp_path, script(swap={"r1 networks": ["lab, office"], "r1 mode": ["diode"],
                               "r1 ports": []}), printed)
    data = tomllib.loads(written(tmp_path))
    assert [i["network"] for i in data["routers"]["router1"]["interfaces"]] == ["lab", "office"]
    assert ["office-1", "lab-1"] in data["topology"]["links"]


def test_no_routers_skips_the_cross_link_questions(tmp_path):
    _, read = run(tmp_path, script(swap={"routers": [""], "r1 name": [], "r1 networks": [],
                                         "r1 mode": [], "r1 ports": [], "cross": [],
                                         "cross end": []}))
    assert not any("link (two" in prompt.lower() and "cross" in prompt.lower()
                   for prompt in read.prompts)
    data = tomllib.loads(written(tmp_path))
    assert "routers" not in data
    assert all(link[0].split("-")[0] == link[1].split("-")[0] for link in data["topology"]["links"])


def test_a_single_network_never_asks_about_routers(tmp_path):
    answers = ["solo", "", "1", "office", "", "3", "", "ring", "90", "flood", "", "office-1", "n", ""]
    name, read = run(tmp_path, answers)
    assert not any("router" in prompt.lower() for prompt in read.prompts)
    assert "routers" not in tomllib.loads(written(tmp_path, name))


def test_no_prompt_offers_internal(tmp_path):
    _, read = run(tmp_path, script())
    assert not any("internal" in prompt.lower() for prompt in read.prompts)


def test_discovery_is_written_only_when_asked_for(tmp_path):
    run(tmp_path / "off", script())
    assert "discovery" not in tomllib.loads(written(tmp_path / "off"))["topology"]
    run(tmp_path, script(swap={"infection": ["scan-c"], "discovery": ["y"]}))
    loaded = tomllib.loads(written(tmp_path))
    assert loaded["topology"]["discovery"] is True
    assert loaded["topology"]["infection"] == "scan-c"
    validate_topology(loaded)


def test_background_messages_can_be_disabled_or_left_to_node_defaults(tmp_path):
    run(tmp_path, script(swap={"background": ["n"], "min": [], "max": []}))
    assert tomllib.loads(written(tmp_path))["topology"]["background_messages"] == {"enabled": False}
    run(tmp_path / "defaults", script(swap={"min": [""], "max": [""]}))
    assert "background_messages" not in tomllib.loads(written(tmp_path / "defaults"))["topology"]
    run(tmp_path / "max-only", script(swap={"min": [""], "max": ["3"]}))
    assert tomllib.loads(written(tmp_path / "max-only"))["topology"]["background_messages"] == {
        "max_interval": 3,
    }


def test_end_of_input_part_way_raises_and_writes_nothing(tmp_path):
    with pytest.raises(NoTopologyChosen):
        run(tmp_path, script()[:8])
    assert list(tmp_path.iterdir()) == []


def test_answering_no_to_write_writes_nothing(tmp_path):
    with pytest.raises(NoTopologyChosen):
        run(tmp_path, script(swap={"write": ["n"]}))
    assert list(tmp_path.iterdir()) == []


def test_a_topology_the_validator_rejects_is_not_written(tmp_path, monkeypatch):
    def reject(data):
        raise ValueError("rejected for the test")

    monkeypatch.setattr(wizard, "validate_topology", reject)
    with pytest.raises(NoTopologyChosen, match="rejected for the test"):
        run(tmp_path, script())
    assert list(tmp_path.iterdir()) == []


def test_a_link_across_two_routers_is_written_with_router_routes_and_validates(tmp_path):
    # A - router1 - B - router2 - C, the chain in docs/adr/0007-routers-own-their-routes.md.
    answers = ["chain3", "", "3"]
    for network in "ABC":
        answers += [network, "", "1", "", ""]
    answers += ["2", "", "A, B", "allow", "", "B, C", "allow",
                "A-1 C-1", "", "", "", "", "", "n", ""]
    run(tmp_path, answers)
    loaded = tomllib.loads(written(tmp_path, "chain3"))
    validate_topology(loaded)
    assert loaded["routers"]["router1"]["routes"] == ["10.0.3.0/24,10.0.2.2"]
    assert loaded["routers"]["router2"]["routes"] == ["10.0.1.0/24,10.0.2.1"]


def test_main_returns_0_after_writing_and_1_on_end_of_input(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", scripted(*script(swap={"net2 links": ["mesh"], "net2 p": []})))
    assert wizard.main(["--root", str(tmp_path)]) == 0
    path = tmp_path / "wizard-demo" / "topology.toml"
    assert str(path) in capsys.readouterr().out
    validate_topology(tomllib.loads(path.read_text(encoding="utf-8")))

    monkeypatch.setattr("builtins.input", scripted("other"))
    assert wizard.main(["--root", str(tmp_path)]) == 1
    assert not (tmp_path / "other").exists()
