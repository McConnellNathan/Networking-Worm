"""Topology rules for messaging: links, routability, observer placement, commands.

Everything here is pure data or uses an inert runner. No Podman, no VM.
"""

import copy
import subprocess

import pytest

from containers.topologies import manager
from containers.topologies.manager import (
    generate_start_commands,
    can_open_connection,
    generate_stop_commands,
    get_links,
    link_is_routable,
    load_topology,
    observer_interfaces,
    run_topology,
    validate_topology,
)

ALL_TOPOLOGIES = ("flat", "segmented", "dmz", "star", "chain", "diode", "ring",
                  "enterprise", "purdue", "random_mesh")


def two_networks(mode="filter", ports=(5000,), **router_extra):
    """a,b on net-a; c on net-b; one router between them."""
    return {
        "topology": {"name": "t"},
        "networks": {
            "net-a": {"subnet": "10.0.1.0/24", "internal": True},
            "net-b": {"subnet": "10.0.2.0/24", "internal": True},
        },
        "nodes": {
            "a": {"network": "net-a", "ip": "10.0.1.10"},
            "b": {"network": "net-a", "ip": "10.0.1.11"},
            "c": {"network": "net-b", "ip": "10.0.2.10"},
        },
        "router": {
            "name": "r1", "firewall_mode": mode, "allowed_ports": list(ports),
            "interfaces": [{"network": "net-a", "ip": "10.0.1.1"},
                           {"network": "net-b", "ip": "10.0.2.1"}],
            **router_extra,
        },
    }


def with_settings(topo, **settings):
    topo = copy.deepcopy(topo)
    topo["topology"].update(settings)
    return topo


def node_command(cmds, name):
    return next(c for c in cmds if c[:3] == ["podman", "run", "-d"] and c[c.index("--name") + 1] == name)


def flag_values(cmd, flag):
    return [cmd[i + 1] for i, part in enumerate(cmd) if part == flag]


# --- links -----------------------------------------------------------------

def test_links_are_optional_and_declared_once_for_both_directions():
    assert get_links(two_networks()) == []
    topo = with_settings(two_networks(), links=[["a", "b"], ["b", "c"]])
    assert get_links(topo) == [("a", "b"), ("b", "c")]


@pytest.mark.parametrize("links, message", [
    ([["a", "zzz"]], "unknown node"),
    ([["a", "a"]], "itself"),
    ([["a", "b"], ["b", "a"]], "duplicate"),
    ([["a", "b", "c"]], "two node names"),
    ("a-b", "list"),
])
def test_malformed_links_are_rejected_at_load(links, message):
    with pytest.raises(ValueError, match=message):
        validate_topology(with_settings(two_networks(), links=links))


# --- routability -----------------------------------------------------------

def test_same_network_is_routable_without_a_router():
    assert link_is_routable(two_networks(mode="drop"), "a", "b")


@pytest.mark.parametrize("mode, ports, expected", [
    ("allow", [], True),
    ("filter", [5000], True),
    ("filter", [8080], False),
    ("drop", [5000], False),
])
def test_router_firewall_mode_decides_cross_network_links(mode, ports, expected):
    topo = two_networks(mode=mode, ports=ports)
    assert link_is_routable(topo, "a", "c") is expected
    assert link_is_routable(topo, "c", "a") is expected


def test_filter_router_follows_a_custom_node_port():
    topo = with_settings(two_networks(mode="filter", ports=[6000]), port=6000)
    assert link_is_routable(topo, "a", "c")


def test_multi_hop_needs_every_router_on_the_path_to_pass():
    topo = two_networks(mode="allow")
    del topo["router"]
    topo["networks"]["net-c"] = {"subnet": "10.0.3.0/24", "internal": True}
    topo["nodes"]["d"] = {"network": "net-c", "ip": "10.0.3.10"}
    topo["routers"] = {
        "r1": {"firewall_mode": "allow",
               "interfaces": [{"network": "net-a", "ip": "10.0.1.1"}, {"network": "net-b", "ip": "10.0.2.1"}]},
        "r2": {"firewall_mode": "allow",
               "interfaces": [{"network": "net-b", "ip": "10.0.2.2"}, {"network": "net-c", "ip": "10.0.3.1"}]},
    }
    assert link_is_routable(topo, "a", "d")
    topo["routers"]["r2"]["firewall_mode"] = "drop"
    assert not link_is_routable(topo, "a", "d")
    assert link_is_routable(topo, "a", "c")


def test_link_across_a_diode_is_routable_in_either_argument_order():
    # A diode lets only its first-listed network open connections. The link is
    # still routable: one side can dial, so messages flow one way.
    topo = two_networks(mode="diode")
    assert link_is_routable(topo, "a", "c")
    assert link_is_routable(topo, "c", "a")


def test_diode_only_opens_connections_from_its_first_network():
    topo = two_networks(mode="diode")
    assert can_open_connection(topo, "a", "c")
    assert not can_open_connection(topo, "c", "a")
    assert can_open_connection(topo, "a", "b")


def test_diode_chain_is_not_routable_when_it_points_away_from_the_middle():
    # net-a -> net-b and net-c -> net-b via two diodes: a and c (on net-b)
    # are reachable, but neither net-a nor net-c can reach the other.
    topo = two_networks(mode="allow")
    del topo["router"]
    topo["networks"]["net-c"] = {"subnet": "10.0.3.0/24", "internal": True}
    topo["nodes"]["d"] = {"network": "net-c", "ip": "10.0.3.10"}
    topo["routers"] = {
        "r1": {"firewall_mode": "diode",
               "interfaces": [{"network": "net-a", "ip": "10.0.1.1"}, {"network": "net-b", "ip": "10.0.2.1"}]},
        "r2": {"firewall_mode": "diode",
               "interfaces": [{"network": "net-c", "ip": "10.0.3.1"}, {"network": "net-b", "ip": "10.0.2.2"}]},
    }
    assert link_is_routable(topo, "a", "c")
    assert not link_is_routable(topo, "a", "d")
    assert not link_is_routable(topo, "d", "a")


def test_unroutable_link_is_rejected_at_load():
    topo = with_settings(two_networks(mode="drop"), links=[["a", "c"]])
    with pytest.raises(ValueError, match="not routable"):
        validate_topology(topo)


# --- routes: packets must arrive both ways ----------------------------------

def three_network_chain(links):
    """net-a -r1- net-b -r2- net-c, with the routes the wizard writes for each network."""
    return {
        "topology": {"name": "chain3", "links": links},
        "networks": {
            "net-a": {"subnet": "10.0.1.0/24", "internal": True,
                      "routes": ["10.0.2.0/24,10.0.1.1", "10.0.3.0/24,10.0.1.1"]},
            "net-b": {"subnet": "10.0.2.0/24", "internal": True,
                      "routes": ["10.0.1.0/24,10.0.2.1", "10.0.3.0/24,10.0.2.2"]},
            "net-c": {"subnet": "10.0.3.0/24", "internal": True,
                      "routes": ["10.0.1.0/24,10.0.3.1", "10.0.2.0/24,10.0.3.1"]},
        },
        "nodes": {
            "a": {"network": "net-a", "ip": "10.0.1.10"},
            "b": {"network": "net-b", "ip": "10.0.2.10"},
            "c": {"network": "net-c", "ip": "10.0.3.10"},
        },
        "routers": {
            "r1": {"firewall_mode": "allow",
                   "interfaces": [{"network": "net-a", "ip": "10.0.1.1"},
                                  {"network": "net-b", "ip": "10.0.2.1"}]},
            "r2": {"firewall_mode": "allow",
                   "interfaces": [{"network": "net-b", "ip": "10.0.2.2"},
                                  {"network": "net-c", "ip": "10.0.3.1"}]},
        },
    }


def test_a_link_across_two_routers_is_rejected_because_routers_have_no_routes_of_their_own():
    # A router only knows the networks it sits on. Routes it would inherit from a
    # network were written for that network's nodes and are not modelled.
    with pytest.raises(ValueError) as caught:
        validate_topology(three_network_chain([["a", "c"]]))
    message = str(caught.value)
    assert "'a' and 'c'" in message
    assert "from 'a' to 'c'" in message
    assert "router 'r1'" in message
    assert "net-c" in message


def with_router_routes(topo):
    """The chain with the routes the wizard writes for each router."""
    topo["routers"]["r1"]["routes"] = ["10.0.3.0/24,10.0.2.2"]
    topo["routers"]["r2"]["routes"] = ["10.0.1.0/24,10.0.2.1"]
    return topo


def test_a_link_across_two_routers_validates_once_the_routers_have_their_own_routes():
    validate_topology(with_router_routes(three_network_chain([["a", "c"]])))


def test_a_router_route_to_a_subnet_that_is_no_network_is_rejected():
    topo = with_router_routes(three_network_chain([["a", "b"]]))
    topo["routers"]["r1"]["routes"] = ["10.0.9.0/24,10.0.2.2"]
    with pytest.raises(ValueError, match=r"Router 'r1' route '10\.0\.9\.0/24,10\.0\.2\.2': "
                                         r"10\.0\.9\.0/24 is not a network"):
        validate_topology(topo)


def test_a_router_route_whose_next_hop_is_off_the_routers_networks_is_rejected():
    topo = with_router_routes(three_network_chain([["a", "b"]]))
    topo["routers"]["r1"]["routes"] = ["10.0.3.0/24,10.0.3.1"]
    with pytest.raises(ValueError, match=r"Router 'r1' route .*next hop 10\.0\.3\.1 is not "
                                         r"on any of its networks"):
        validate_topology(topo)


def test_a_router_route_to_one_of_its_own_networks_is_rejected():
    # ip route replace would overwrite the router's connected route.
    topo = with_router_routes(three_network_chain([["a", "b"]]))
    topo["routers"]["r1"]["routes"] = ["10.0.1.0/24,10.0.2.2"]
    with pytest.raises(ValueError, match=r"Router 'r1' route .*'net-a' is its own network"):
        validate_topology(topo)


def test_a_router_route_with_a_metric_is_rejected():
    topo = with_router_routes(three_network_chain([["a", "b"]]))
    topo["routers"]["r1"]["routes"] = ["10.0.3.0/24,10.0.2.2,100"]
    with pytest.raises(ValueError, match=r"Router 'r1' route '10\.0\.3\.0/24,10\.0\.2\.2,100' "
                                         r"must be 'subnet,next_hop'"):
        validate_topology(topo)


def test_router_routes_that_are_not_a_list_are_rejected():
    topo = with_router_routes(three_network_chain([["a", "b"]]))
    topo["routers"]["r1"]["routes"] = "10.0.3.0/24,10.0.2.2"
    with pytest.raises(ValueError, match=r"Router 'r1' routes must be a list"):
        validate_topology(topo)


def test_router_routes_that_loop_are_rejected_by_the_trace():
    # r1 sends packets for net-c to its own address on net-b, as the inherited route did.
    topo = with_router_routes(three_network_chain([["a", "c"]]))
    topo["routers"]["r1"]["routes"] = ["10.0.3.0/24,10.0.2.1"]
    with pytest.raises(ValueError, match=r"from 'a' to 'c': they stop at router 'r1': "
                                         r"the routes loop back to it"):
        validate_topology(topo)


def test_links_across_one_router_with_matching_network_routes_validate():
    validate_topology(three_network_chain([["a", "b"], ["b", "c"]]))


def test_a_node_whose_network_has_no_route_to_the_far_network_is_rejected():
    topo = three_network_chain([["a", "b"]])
    topo["networks"]["net-b"]["routes"] = ["10.0.3.0/24,10.0.2.2"]
    with pytest.raises(ValueError, match=r"from 'b' to 'a': they stop at node 'b': "
                                         r"network 'net-b' has no route to 10\.0\.1\.10"):
        validate_topology(topo)


def test_a_route_whose_next_hop_is_no_router_is_rejected():
    topo = three_network_chain([["a", "b"]])
    topo["networks"]["net-a"]["routes"] = ["10.0.2.0/24,10.0.1.254"]
    with pytest.raises(ValueError, match=r"from 'a' to 'b'.*next hop 10\.0\.1\.254 is not a router"):
        validate_topology(topo)


def test_a_malformed_route_is_rejected_by_name():
    topo = three_network_chain([["a", "b"]])
    topo["networks"]["net-a"]["routes"] = ["10.0.2.0/24"]
    with pytest.raises(ValueError, match="Network 'net-a' route '10.0.2.0/24'"):
        validate_topology(topo)


# --- addresses and observer ------------------------------------------------

def test_observer_takes_host_address_250_on_every_network():
    assert observer_interfaces(two_networks()) == [
        {"network": "net-a", "ip": "10.0.1.250"},
        {"network": "net-b", "ip": "10.0.2.250"},
    ]


@pytest.mark.parametrize("change", [
    lambda t: t["nodes"]["a"].update(ip="10.0.1.250"),
    lambda t: t["router"]["interfaces"][1].update(ip="10.0.2.250"),
    lambda t: t["networks"]["net-a"].update(gateway="10.0.1.250"),
    lambda t: t["networks"]["net-a"].update(subnet="10.0.1.0/28"),
])
def test_observer_address_clash_or_small_subnet_is_rejected(change):
    topo = two_networks()
    change(topo)
    if topo["networks"]["net-a"]["subnet"].endswith("/28"):
        topo["nodes"]["a"]["ip"] = "10.0.1.2"
        topo["nodes"]["b"]["ip"] = "10.0.1.3"
    with pytest.raises(ValueError, match="observer"):
        validate_topology(topo)


@pytest.mark.parametrize("change, message", [
    (lambda t: t["nodes"]["a"].update(ip="10.0.9.10"), "not inside"),
    (lambda t: t["nodes"]["a"].update(network="nowhere"), "unknown network"),
    (lambda t: t["nodes"]["a"].update(ip="8.8.8.8"), "not inside"),
    (lambda t: t["nodes"].update(observer={"network": "net-a", "ip": "10.0.1.50"}), "reserved"),
    (lambda t: t["networks"]["net-a"].update(subnet="8.8.8.0/24"), "private"),
    (lambda t: t["nodes"]["a"].update(network_mode="host"), "host networking"),
    (lambda t: t["nodes"]["a"].update(ports=["8080:80"]), "publishes ports"),
    (lambda t: t["router"].update(ports=["8080:80"]), "publishes ports"),
    (lambda t: t["networks"]["net-a"].update(internal=False), "internal=true"),
])
def test_bad_node_and_network_addresses_are_rejected(change, message):
    topo = two_networks()
    change(topo)
    with pytest.raises(ValueError, match=message):
        validate_topology(topo)


@pytest.mark.parametrize("settings, message", [
    ({"port": 0}, "port"),
    ({"port": "5000"}, "port"),
    ({"duration": 0}, "duration"),
    ({"join_timeout": -1}, "join_timeout"),
    ({"initial_infected": ["zzz"]}, "unknown node"),
    ({"initial_infected": "a"}, "list"),
    ({"infection": "does-not-exist"}, "unknown infection"),
])
def test_bad_experiment_settings_are_rejected(settings, message):
    with pytest.raises(ValueError, match=message):
        validate_topology(with_settings(two_networks(), **settings))


@pytest.mark.parametrize("name", ALL_TOPOLOGIES)
def test_every_shipped_topology_loads(name):
    assert load_topology(name)["topology"]["name"] == name


# --- generated commands ----------------------------------------------------

def test_commands_run_in_order_networks_routers_observer_nodes():
    cmds = generate_start_commands(load_topology("segmented"))
    kinds = []
    for c in cmds:
        if c[:3] == ["podman", "network", "create"]:
            kinds.append("network")
        elif c[:3] == ["podman", "network", "connect"]:
            kinds.append("connect-" + c[-1])
        else:
            kinds.append(c[c.index("--name") + 1])
    assert kinds == ["network", "network", "boundary-router", "connect-boundary-router",
                     "observer", "connect-observer", "node-a", "node-b", "node-c", "node-d"]


def test_observer_container_listens_everywhere_but_cannot_forward_or_publish():
    cmds = generate_start_commands(load_topology("segmented"))
    observer = node_command(cmds, "observer")
    text = " ".join(observer)
    assert "NET_ADMIN" not in text and "ip_forward" not in text
    assert "-p" not in observer and "--publish" not in observer and "--privileged" not in observer
    assert "net-a:ip=10.0.1.250" in observer
    assert ["podman", "network", "connect", "--ip", "10.0.2.250", "net-b", "observer"] in cmds
    assert "experiment-observer-db:/data:Z" in observer
    tail = observer[observer.index("python3"):]
    assert tail[:2] == ["python3", "/app/agent/observer.py"]
    assert flag_values(tail, "--host") == ["0.0.0.0"]
    assert flag_values(tail, "--db") == ["/data/experiments.sqlite"]
    assert "--no-open-ui" in tail and "--auto" in tail
    assert flag_values(tail, "--expect-node") == ["node-a", "node-b", "node-c", "node-d"]
    assert flag_values(tail, "--expect-link") == ["node-a:node-b", "node-b:node-c", "node-c:node-d"]
    assert flag_values(tail, "--duration") == ["60"]
    assert flag_values(tail, "--join-timeout") == ["60"]


def test_each_node_dials_and_admits_exactly_its_linked_nodes():
    cmds = generate_start_commands(load_topology("segmented"))
    expected = {
        "node-a": (["10.0.1.11:5000"], ["node-b"], "10.0.1.250:7000"),
        "node-b": (["10.0.1.10:5000", "10.0.2.10:5000"], ["node-a", "node-c"], "10.0.1.250:7000"),
        "node-c": (["10.0.1.11:5000", "10.0.2.11:5000"], ["node-b", "node-d"], "10.0.2.250:7000"),
        "node-d": (["10.0.2.10:5000"], ["node-c"], "10.0.2.250:7000"),
    }
    for name, (peers, admitted, observer) in expected.items():
        cmd = node_command(cmds, name)
        tail = cmd[cmd.index("python3"):]
        assert tail[:2] == ["python3", "/app/agent/node.py"]
        assert flag_values(tail, "--node-id") == [name]
        assert flag_values(tail, "--listen-port") == ["5000"]
        assert flag_values(tail, "--peer") == peers
        assert flag_values(tail, "--allow-node-id") == admitted
        assert flag_values(tail, "--observer") == [observer]
        assert flag_values(tail, "--host") == [cmd[cmd.index("--ip") + 1]]
        assert "-p" not in cmd and "--privileged" not in cmd


def test_unlinked_nodes_get_no_peers_and_admit_nobody():
    cmds = generate_start_commands(validate_topology(two_networks()))
    for name in "abc":
        tail = node_command(cmds, name)
        assert flag_values(tail, "--peer") == []
        assert flag_values(tail, "--allow-node-id") == []


def test_infection_and_initial_infected_reach_only_the_named_nodes():
    topo = validate_topology(with_settings(
        two_networks(), links=[["a", "b"]], infection="flood", initial_infected=["b"], duration=5))
    cmds = generate_start_commands(topo)
    for name in "abc":
        cmd = node_command(cmds, name)
        assert flag_values(cmd, "--infection") == ["flood"]
        assert ("--initially-infected" in cmd) is (name == "b")
    assert flag_values(node_command(cmds, "observer"), "--duration") == ["5"]


def test_generated_node_arguments_are_accepted_by_the_node_cli():
    """The manager and node.py must agree on flags; parse every generated command."""
    import node
    for name in ("flat", "segmented"):
        for cmd in generate_start_commands(load_topology(name)):
            if "/app/agent/node.py" in cmd:
                args = node.parse_args(cmd[cmd.index("/app/agent/node.py") + 1:])
                assert args.node_id == cmd[cmd.index("--name") + 1]


def test_generated_observer_arguments_are_accepted_by_the_observer_cli():
    import observer
    for name in ("flat", "segmented"):
        for cmd in generate_start_commands(load_topology(name)):
            if "/app/agent/observer.py" in cmd:
                args = observer.parse_args(cmd[cmd.index("/app/agent/observer.py") + 1:])
                assert args.auto and args.host == "0.0.0.0"
                # Every run records which topology produced it.
                assert args.topology == name


def test_stop_also_removes_the_observer_but_keeps_its_database_volume():
    cmds = generate_stop_commands(load_topology("flat"))
    assert ["podman", "rm", "-f", "observer"] in cmds
    assert not any("volume" in c for c in cmds)
    assert cmds.index(["podman", "rm", "-f", "observer"]) < cmds.index(["podman", "network", "rm", "flat-net"])


# --- run: start, wait for the observer, always stop -------------------------

def recording_runner(wait_stdout="0\n", fail_on=None):
    executed = []

    def runner(cmd):
        executed.append(cmd)
        if fail_on is not None and cmd[:len(fail_on)] == fail_on:
            raise subprocess.CalledProcessError(125, cmd)
        out = wait_stdout if cmd[:2] == ["podman", "wait"] else ""
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")

    return executed, runner


def test_run_starts_waits_for_observer_then_stops_everything():
    executed, runner = recording_runner()
    assert run_topology("flat", runner=runner) == 0
    topo = load_topology("flat")
    start, stop = generate_start_commands(topo), generate_stop_commands(topo)
    assert executed == start + [["podman", "wait", "observer"]] + stop


def test_run_reports_the_observer_exit_code():
    _, runner = recording_runner(wait_stdout="3\n")
    assert run_topology("flat", runner=runner) == 3


@pytest.mark.parametrize("fail_on", [["podman", "wait"], ["podman", "run"], ["podman", "network", "create"]])
def test_run_always_issues_stop_commands_when_a_step_fails(fail_on):
    executed, runner = recording_runner(fail_on=fail_on)
    with pytest.raises(subprocess.CalledProcessError):
        run_topology("flat", runner=runner)
    stop = generate_stop_commands(load_topology("flat"))
    assert executed[-len(stop):] == stop


ROUTE_INSTALLS = [
    ["podman", "exec", "r1", "ip", "route", "replace", "10.0.3.0/24", "via", "10.0.2.2"],
    ["podman", "exec", "r2", "ip", "route", "replace", "10.0.1.0/24", "via", "10.0.2.1"],
]


def routed_chain_file(tmp_path):
    from containers.topologies.wizard import render_toml
    path = tmp_path / "chain3.toml"
    path.write_text(render_toml(with_router_routes(three_network_chain([["a", "c"]]))))
    return path


def test_router_routes_are_installed_once_every_router_is_connected_and_before_the_nodes():
    cmds = generate_start_commands(validate_topology(with_router_routes(
        three_network_chain([["a", "c"]]))))
    installs = [cmds.index(c) for c in ROUTE_INSTALLS]
    last_connect = max(i for i, c in enumerate(cmds)
                       if c[:3] == ["podman", "network", "connect"] and c[-1] in ("r1", "r2"))
    observer = cmds.index(node_command(cmds, "observer"))
    assert last_connect < installs[0] < installs[1] < observer


def test_topologies_without_router_routes_install_none():
    for name in ALL_TOPOLOGIES:
        assert not any(c[:2] == ["podman", "exec"] for c in generate_start_commands(load_topology(name)))


def test_dry_run_start_prints_the_route_installs(tmp_path, capsys):
    assert manager.main(["start", str(routed_chain_file(tmp_path)), "--dry-run"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert [" ".join(c) for c in ROUTE_INSTALLS] == [line for line in out if "ip route" in line]


def test_a_route_that_fails_to_install_stops_the_start_and_everything_is_removed(tmp_path):
    path = routed_chain_file(tmp_path)
    executed, runner = recording_runner(fail_on=["podman", "exec", "r1"])
    with pytest.raises(subprocess.CalledProcessError):
        run_topology(path, runner=runner)
    stop = generate_stop_commands(load_topology(path))
    assert executed == executed[:executed.index(ROUTE_INSTALLS[0]) + 1] + stop
    assert not any("/app/agent/node.py" in c for c in executed)


# --- logs kept for diagnosis -------------------------------------------------

def podman_double(wait_stdout="1\n", fail_on=None):
    """A runner that tracks which containers started; ``podman logs`` only finds those."""
    executed, started = [], set()

    def runner(cmd):
        executed.append(cmd)
        if fail_on is not None and cmd[:len(fail_on)] == fail_on:
            raise subprocess.CalledProcessError(125, cmd)
        if cmd[:3] == ["podman", "run", "-d"]:
            started.add(cmd[cmd.index("--name") + 1])
        if cmd[:2] == ["podman", "logs"]:
            name = cmd[-1]
            if name not in started:
                return subprocess.CompletedProcess(
                    cmd, 125, stdout=f"Error: no container with name or ID \"{name}\" found\n")
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{name} says hello\n")
        out = wait_stdout if cmd[:2] == ["podman", "wait"] else ""
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")

    return executed, runner


def test_a_run_that_records_nothing_keeps_every_router_node_and_observer_log(tmp_path):
    logs = tmp_path / "logs"
    executed, runner = podman_double(wait_stdout="1\n")  # observer hit its join timeout
    assert run_topology(routed_chain_file(tmp_path), runner=runner, log_dir=logs) == 1
    for name in ("observer", "r1", "r2", "a", "b", "c"):
        assert (logs / f"{name}.log").read_text() == f"{name} says hello\n"
    assert not (logs / manager.MISSING_LOGS).exists()
    # Collected before cleanup removes anything.
    first_removal = executed.index(["podman", "rm", "-f", "a"])
    assert all(executed.index(["podman", "logs", n]) < first_removal
               for n in ("observer", "r1", "r2", "a", "b", "c"))


def test_containers_that_never_started_are_reported_missing_and_cleanup_still_runs(tmp_path, capsys):
    logs = tmp_path / "logs"
    path = routed_chain_file(tmp_path)
    executed, runner = podman_double(fail_on=["podman", "exec", "r1"])  # before observer and nodes
    with pytest.raises(subprocess.CalledProcessError):
        run_topology(path, runner=runner, log_dir=logs)
    assert sorted(p.name for p in logs.glob("*.log")) == ["r1.log", "r2.log"]
    missing = (logs / manager.MISSING_LOGS).read_text().splitlines()
    assert [line.split(":")[0] for line in missing] == ["observer", "a", "b", "c"]
    assert 'no container with name or ID "a" found' in missing[1]
    assert "No log for: observer, a, b, c" in capsys.readouterr().err
    stop = generate_stop_commands(load_topology(path))
    assert executed[-len(stop):] == stop


def test_cleanup_runs_even_when_logs_cannot_be_written(tmp_path, capsys):
    blocked = tmp_path / "file"
    blocked.write_text("not a folder")
    executed, runner = podman_double()
    run_topology("flat", runner=runner, log_dir=blocked)
    stop = generate_stop_commands(load_topology("flat"))
    assert executed[-len(stop):] == stop
    assert "Could not save container logs" in capsys.readouterr().err


def test_a_reader_that_raises_marks_that_log_missing(tmp_path):
    def runner(cmd):
        if cmd == ["podman", "logs", "a"]:
            raise OSError("podman vanished")
        return subprocess.CompletedProcess(cmd, 0, stdout="ok\n")
    missing = manager.save_logs(validate_topology(two_networks()), tmp_path, runner)
    assert missing == ["a"]
    assert (tmp_path / manager.MISSING_LOGS).read_text() == "a: podman vanished\n"
    assert (tmp_path / "b.log").read_text() == "ok\n"


def test_cli_run_saves_logs_in_the_experiment_users_home(monkeypatch, tmp_path):
    seen = {}

    def fake_run(name, log_dir=None):
        seen["log_dir"] = log_dir
        return 0

    monkeypatch.setattr(manager.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(manager, "run_topology", fake_run)
    assert manager.main(["run", "flat"]) == 0
    assert seen["log_dir"] == tmp_path / manager.LOG_DIR_NAME


def test_cli_run_returns_nonzero_when_the_experiment_aborts(monkeypatch, capsys):
    monkeypatch.setattr(manager, "run_topology", lambda name, **kwargs: 3)
    assert manager.main(["run", "flat"]) == 3


# --- background messages ---------------------------------------------------

@pytest.mark.parametrize("section, message", [
    ({"min_interval": 0, "max_interval": 2}, "min_interval"),
    ({"min_interval": -1}, "min_interval"),
    ({"min_interval": 5, "max_interval": 2}, "min_interval"),
    ({"min_interval": "1"}, "number"),
    ({"max_interval": float("inf")}, "finite"),
    ({"enabled": "yes"}, "enabled"),
    ({"rate": 3}, "unknown"),
    ("on", "table"),
])
def test_invalid_background_message_settings_are_rejected(section, message):
    with pytest.raises(ValueError, match=message):
        validate_topology(with_settings(two_networks(), background_messages=section))


def test_nodes_use_their_own_background_defaults_unless_the_topology_overrides_them():
    import node
    default = node_command(generate_start_commands(validate_topology(two_networks())), "a")
    assert "--background-interval" not in default and "--no-background-messages" not in default

    topo = validate_topology(with_settings(
        two_networks(), background_messages={"min_interval": 1, "max_interval": 1234567.25}))
    cmd = node_command(generate_start_commands(topo), "a")
    args = node.parse_args(cmd[cmd.index("/app/agent/node.py") + 1:])
    assert args.background_interval == (1.0, 1234567.25)

    topo = validate_topology(with_settings(
        two_networks(), background_messages={"enabled": False}))
    cmd = node_command(generate_start_commands(topo), "a")
    args = node.parse_args(cmd[cmd.index("/app/agent/node.py") + 1:])
    assert args.background_interval is None


def test_node_cli_defaults_and_rejects_bad_background_intervals():
    import node
    from protocol.background import DEFAULT_MAX_INTERVAL, DEFAULT_MIN_INTERVAL
    args = node.parse_args(["--node-id", "a"])
    assert args.background_interval == (DEFAULT_MIN_INTERVAL, DEFAULT_MAX_INTERVAL)
    for bad in (["0", "1"], ["3", "2"], ["x", "2"]):
        with pytest.raises(SystemExit):
            node.parse_args(["--node-id", "a", "--background-interval", *bad])


def test_a_reader_failure_without_a_message_is_still_reported_missing(tmp_path):
    def runner(cmd):
        raise OSError()
    missing = manager.save_logs(validate_topology(two_networks()), tmp_path, runner)
    assert missing == ["observer", "r1", "a", "b", "c"]
    assert (tmp_path / manager.MISSING_LOGS).read_text().startswith("observer: OSError\n")
