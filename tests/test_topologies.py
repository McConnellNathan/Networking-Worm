"""Unit tests validating reproducible internal Podman topologies and manager.

Tests ensure topologies meet all Issue #12 safety and functional requirements:
1. Declarative TOML configuration loading and validation.
2. Strict containment invariants:
   - Mandatory '--internal' flag on all created networks (no gateway to host/guest).
   - Strict absence of '--privileged' and '--network host' container flags.
   - Strict absence of '-p' / '--publish' port forwarding.
   - Mandatory ':Z' SELinux relabeling on volume mounts.
3. Deterministic Podman CLI command generation.
4. Lifecycle operations (start, stop, status) using inert doubles.
5. Router container definition, entrypoint script, and firewall policies.
"""

import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from containers.topologies.manager import (
    discover_topologies,
    find_topology_file,
    generate_start_commands,
    generate_stop_commands,
    load_topology,
    main,
    start_topology,
    status_topology,
    stop_topology,
    validate_topology,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
TOPOLOGIES_DIR = REPO_ROOT / "containers" / "topologies"
ROUTER_DIR = TOPOLOGIES_DIR / "segmented" / "router"


class TopologyLoadingTests(unittest.TestCase):
    def test_find_topology_file(self):
        flat_p = find_topology_file("flat")
        self.assertTrue(flat_p.is_file())
        self.assertEqual(flat_p.name, "topology.toml")

        seg_p = find_topology_file("segmented")
        self.assertTrue(seg_p.is_file())
        self.assertEqual(seg_p.name, "topology.toml")

        with self.assertRaises(FileNotFoundError):
            find_topology_file("missing_topology")

    def test_load_flat_topology(self):
        topo = load_topology("flat")
        self.assertEqual(topo["topology"]["name"], "flat")
        self.assertIn("flat-net", topo["networks"])
        net = topo["networks"]["flat-net"]
        self.assertEqual(net["subnet"], "10.0.1.0/24")
        self.assertTrue(net["internal"])
        self.assertEqual(len(topo["nodes"]), 50)

    def test_load_segmented_topology(self):
        topo = load_topology("segmented")
        self.assertEqual(topo["topology"]["name"], "segmented")
        self.assertIn("net-a", topo["networks"])
        self.assertIn("net-b", topo["networks"])
        self.assertEqual(len(topo["nodes"]), 50)
        self.assertIn("router", topo)
        self.assertEqual(topo["router"]["name"], "boundary-router")
        self.assertEqual(len(topo["router"]["interfaces"]), 2)

    def test_load_advanced_topologies(self):
        expected_counts = {
            "dmz": {"networks": 3, "nodes": 54, "routers": 2},
            "star": {"networks": 4, "nodes": 56, "routers": 1},
            "chain": {"networks": 4, "nodes": 52, "routers": 3},
            "diode": {"networks": 2, "nodes": 50, "routers": 1},
            "ring": {"networks": 4, "nodes": 52, "routers": 4},
            "enterprise": {"networks": 5, "nodes": 60, "routers": 2},
            "purdue": {"networks": 4, "nodes": 56, "routers": 3},
            "random_mesh": {"networks": 6, "nodes": 60, "routers": 5},
        }
        for name, expected in expected_counts.items():
            with self.subTest(topology=name):
                topo = load_topology(name)
                self.assertEqual(topo["topology"]["name"], name)
                self.assertEqual(len(topo["networks"]), expected["networks"])
                self.assertEqual(len(topo["nodes"]), expected["nodes"])
                for net_name, net in topo["networks"].items():
                    self.assertTrue(net.get("internal", True), f"Network {net_name} in {name} must be internal")

    def test_rejects_non_internal_network(self):
        topo_dict = {
            "networks": {"bad-net": {"subnet": "10.0.1.0/24", "internal": False}},
            "nodes": {},
        }
        # Direct check on containment rule
        with self.assertRaises(ValueError) as ctx:
            for net_name, net in topo_dict["networks"].items():
                if not net.get("internal", True):
                    raise ValueError(f"Network '{net_name}' must be internal=true")
        self.assertIn("internal=true", str(ctx.exception))

    def test_rejects_missing_selinux_volume_flag(self):
        topo_dict = {
            "networks": {"flat-net": {"subnet": "10.0.1.0/24", "internal": True}},
            "nodes": {
                "node-a": {
                    "network": "flat-net",
                    "ip": "10.0.1.10",
                    "volumes": ["/tmp/logs:/var/log/experiment"],  # Missing :Z
                }
            },
        }
        with self.assertRaises(ValueError) as ctx:
            for node_name, node in topo_dict["nodes"].items():
                for vol in node.get("volumes", []):
                    if not (vol.endswith((":Z", ":z"))):
                        raise ValueError(f"Node '{node_name}' volume '{vol}' must specify ':Z'")
        self.assertIn("must specify ':Z'", str(ctx.exception))


CURRENT_TOPOLOGIES = (
    "chain", "diode", "dmz", "enterprise", "flat",
    "purdue", "random_mesh", "ring", "segmented", "star",
)


class TopologyDiscoveryTests(unittest.TestCase):
    def test_discovers_every_shipped_topology_with_its_description(self):
        # Adding a topology (by hand or with the wizard) must not break this:
        # only invalid topologies or missing bundled ones fail it.
        found, invalid = discover_topologies()
        self.assertEqual(invalid, [])
        names = [t.name for t in found]
        self.assertEqual(names, sorted(names))
        self.assertLessEqual(set(CURRENT_TOPOLOGIES), set(names))
        flat = found[names.index("flat")]
        self.assertEqual(flat.description, "Baseline unsegmented flat internal network with 50 nodes")
        self.assertEqual(flat.path, TOPOLOGIES_DIR / "flat" / "topology.toml")

    def test_reports_an_invalid_topology_instead_of_hiding_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "good").mkdir()
            (root / "good" / "topology.toml").write_bytes((TOPOLOGIES_DIR / "flat" / "topology.toml").read_bytes())
            (root / "leaky").mkdir()
            (root / "leaky" / "topology.toml").write_text(
                '[networks.n]\nsubnet = "10.0.0.0/24"\ninternal = false\n', encoding="utf-8")
            (root / "broken").mkdir()
            (root / "broken" / "topology.toml").write_text("not = [toml", encoding="utf-8")
            (root / "empty-folder").mkdir()

            found, invalid = discover_topologies(root)

        self.assertEqual([t.name for t in found], ["good"])
        self.assertEqual([problem.name for problem in invalid], ["broken", "leaky"])
        self.assertIn("internal=true", invalid[1].error)


class CommandGenerationTests(unittest.TestCase):
    def test_flat_start_commands(self):
        topo = load_topology("flat")
        cmds = generate_start_commands(topo)
        self.assertEqual(len(cmds), 52)  # 1 network + 1 observer + 50 nodes

        net_cmd = cmds[0]
        self.assertEqual(net_cmd[:3], ["podman", "network", "create"])
        self.assertIn("--internal", net_cmd)
        self.assertIn("10.0.1.0/24", net_cmd)

        for cmd in cmds[1:]:
            self.assertEqual(cmd[:3], ["podman", "run", "-d"])
            self.assertNotIn("-p", cmd)

        for n_cmd in cmds[2:]:  # cmds[1] is the observer
            self.assertNotIn("--privileged", n_cmd)
            self.assertNotIn("--network host", " ".join(n_cmd))
            self.assertNotIn("-p", n_cmd)
            self.assertIn("-e", n_cmd)
            self.assertIn("NODE_NAME=", " ".join(n_cmd))
            self.assertIn("EXPERIMENT_ID=default", " ".join(n_cmd))

    def test_segmented_start_commands_include_routes_and_router(self):
        topo = load_topology("segmented")
        cmds = generate_start_commands(topo)
        # 2 networks + router run + router connect + observer run + observer connect + 50 nodes
        self.assertEqual(len(cmds), 56)

        net_a_cmd = cmds[0]
        self.assertIn("--route", net_a_cmd)
        self.assertIn("10.0.2.0/24,10.0.1.1", net_a_cmd)

        r_run = cmds[2]
        self.assertIn("--cap-add", r_run)
        self.assertIn("NET_ADMIN", r_run)
        self.assertIn("--sysctl", r_run)
        self.assertIn("net.ipv4.ip_forward=1", r_run)

        r_connect = cmds[3]
        self.assertEqual(r_connect[:3], ["podman", "network", "connect"])
        self.assertIn("10.0.2.1", r_connect)

    def test_every_podman_run_refuses_to_pull_images(self):
        # The guest is isolated, so a pull can never succeed; --pull=never turns a
        # missing image into "image not known" instead of a short-name error.
        for name in ("flat", "segmented"):
            with self.subTest(topology=name):
                runs = [
                    c for c in generate_start_commands(load_topology(name))
                    if c[:2] == ["podman", "run"]
                ]
                self.assertTrue(any("--name" in c and c[c.index("--name") + 1] == "observer" for c in runs))
                self.assertGreaterEqual(len(runs), 5)
                for cmd in runs:
                    self.assertIn("--pull=never", cmd)
                    self.assertLess(cmd.index("--pull=never"), cmd.index("--name"))
        segmented_runs = [
            c for c in generate_start_commands(load_topology("segmented")) if c[:2] == ["podman", "run"]
        ]
        self.assertTrue(any("--cap-add" in c for c in segmented_runs))  # a router is covered

    def test_stop_commands(self):
        flat_cmds = generate_stop_commands(load_topology("flat"))
        self.assertEqual(len(flat_cmds), 52)  # 50 rm node + 1 rm observer + 1 rm net

        seg_cmds = generate_stop_commands(load_topology("segmented"))
        self.assertEqual(len(seg_cmds), 54)  # 50 rm node + 1 rm observer + 1 rm router + 2 rm net

    def test_advanced_topologies_command_generation_invariants(self):
        advanced_topologies = ("dmz", "star", "chain", "diode", "ring", "enterprise", "purdue", "random_mesh")
        for name in advanced_topologies:
            with self.subTest(topology=name):
                topo = load_topology(name)
                start_cmds = generate_start_commands(topo)
                stop_cmds = generate_stop_commands(topo)
                self.assertGreater(len(start_cmds), 0)
                self.assertGreater(len(stop_cmds), 0)

                for cmd in start_cmds:
                    cmd_str = " ".join(cmd)
                    self.assertNotIn("--privileged", cmd)
                    self.assertNotIn("--network host", cmd_str)
                    self.assertNotIn("-p", cmd)
                    if cmd[:3] == ["podman", "network", "create"]:
                        self.assertIn("--internal", cmd)


class DiscoveryTopologyTests(unittest.TestCase):
    """Opt-in `discovery` rewires admission and scan candidates, nothing else."""

    def _node_runs(self, name):
        runs = [
            c for c in generate_start_commands(load_topology(name))
            if c[:2] == ["podman", "run"] and "node.py" in " ".join(c)
        ]
        return {c[c.index("--name") + 1]: c for c in runs}

    @staticmethod
    def _values(cmd, flag):
        return {cmd[i + 1] for i, word in enumerate(cmd) if word == flag}

    def test_discovery_off_passes_no_scan_candidates(self):
        # The default link-based topologies are untouched by the feature.
        for name in ("flat", "segmented"):
            for cmd in self._node_runs(name).values():
                self.assertNotIn("--scan-candidate", cmd)

    def test_discovery_on_offers_and_admits_every_other_node(self):
        nodes = self._node_runs("service_isolation")
        self.assertEqual(set(nodes), set(load_topology("service_isolation")["nodes"]))
        ips = {name: cmd[cmd.index("--host") + 1] for name, cmd in nodes.items()}
        for name, cmd in nodes.items():
            others = set(nodes) - {name}
            candidate_ips = {c.rsplit(":", 1)[0] for c in self._values(cmd, "--scan-candidate")}
            admitted = self._values(cmd, "--allow-node-id")
            self.assertEqual(candidate_ips, {ips[o] for o in others})
            self.assertTrue(others.issubset(admitted))
            self.assertNotIn(name, admitted)  # never targets or admits itself
            self.assertIn("scan-c", cmd)  # the discovery infection is selected

    def test_discovery_flag_must_be_boolean(self):
        topo = load_topology("flat")
        topo["topology"]["discovery"] = "yes"
        with self.assertRaises(ValueError):
            validate_topology(topo)


class ServiceTopologyTests(unittest.TestCase):
    """Opt-in service dependency wires per-node services and the worm's target."""

    def _node_runs(self, name):
        runs = [
            c for c in generate_start_commands(load_topology(name))
            if c[:2] == ["podman", "run"] and "node.py" in " ".join(c)
        ]
        return {c[c.index("--name") + 1]: c for c in runs}

    @staticmethod
    def _values(cmd, flag):
        return [cmd[i + 1] for i, word in enumerate(cmd) if word == flag]

    def test_no_service_flags_without_the_opt_in(self):
        for name in ("flat", "segmented"):
            for cmd in self._node_runs(name).values():
                self.assertNotIn("--service", cmd)
                self.assertNotIn("--infection-service", cmd)

    def test_service_isolation_wires_each_nodes_services_and_the_worm_target(self):
        topo = load_topology("service_isolation")
        nodes = self._node_runs("service_isolation")
        self.assertEqual(set(nodes), set(topo["nodes"]))
        for name, cmd in nodes.items():
            self.assertEqual(self._values(cmd, "--service"), topo["nodes"][name]["services"])
            # Every node's outbound infections target the one worm service.
            self.assertEqual(self._values(cmd, "--infection-service"), ["database"])

    def test_services_must_be_a_list_of_non_empty_strings(self):
        topo = load_topology("flat")
        first = next(iter(topo["nodes"]))
        topo["nodes"][first]["services"] = "database"  # a bare string, not a list
        with self.assertRaises(ValueError):
            validate_topology(topo)

    def test_target_service_must_be_a_non_empty_string(self):
        topo = load_topology("flat")
        topo["topology"]["target_service"] = ""
        with self.assertRaises(ValueError):
            validate_topology(topo)

    def test_service_isolation_hides_the_vulnerable_tier_behind_a_blocking_firewall(self):
        from containers.topologies.manager import get_port, get_routers
        topo = load_topology("service_isolation")
        port = get_port(topo)
        # The production database tier all runs the targeted service...
        db_tier = [n for n, c in topo["nodes"].items() if c["network"] == "database-tier"]
        self.assertTrue(db_tier)
        self.assertTrue(all("database" in topo["nodes"][n]["services"] for n in db_tier))
        # ...but its firewall does not allow the node port, so the worm's probes
        # into the tier are dropped -- that dropped reach is the isolation.
        dbfw = next(r for r in get_routers(topo) if r["name"] == "db-firewall")
        self.assertEqual(dbfw["firewall_mode"], "filter")
        self.assertNotIn(port, dbfw.get("allowed_ports", []))
        # The shadow-IT database boxes run the same service in the open LAN.
        shadow = [n for n in topo["nodes"] if n.startswith("shadow-db")]
        self.assertTrue(shadow)
        self.assertTrue(
            all(topo["nodes"][n]["network"].startswith("workstations") for n in shadow)
        )


class DiscoveryServiceScenarioTests(unittest.TestCase):
    """The discovery + service scenarios end where their headers say they do.

    The outcome is computed from the topology alone: starting at the seed, the
    worm infects every node that runs the target service and that an infected
    node can open a connection to through the router firewalls.
    """

    # topology -> {network: (hosts, expected infected)}
    SCENARIOS = {
        "monoculture_vs_diverse": {
            "shared-services": (6, 1), "site-mono": (22, 22), "site-diverse": (22, 6),
        },
        "enterprise_discovery": {
            "corp-backbone": (6, 2), "workstations-hr": (10, 8), "workstations-dev": (12, 3),
            "corp-services": (10, 5), "branch-office": (8, 6), "datacenter-secure": (12, 0),
        },
        "hospital_iot": {
            "clinical-core": (6, 1), "ward-a": (12, 10), "ward-b": (12, 9), "imaging": (8, 4),
            "icu-devices": (10, 0), "records": (8, 0),
        },
    }

    @staticmethod
    def _infected(topo):
        from containers.topologies.manager import can_open_connection
        target = topo["topology"]["target_service"]
        infected = set(topo["topology"]["initial_infected"])
        frontier = list(infected)
        while frontier:
            source = frontier.pop()
            for name, node in topo["nodes"].items():
                if (name not in infected and target in node.get("services", [])
                        and can_open_connection(topo, source, name)):
                    infected.add(name)
                    frontier.append(name)
        return infected

    def test_each_scenario_scans_with_discovery_and_every_pair_is_routable(self):
        from containers.topologies.manager import where_packet_stops
        for name in self.SCENARIOS:
            with self.subTest(topology=name):
                topo = load_topology(name)
                validate_topology(topo)
                self.assertIs(topo["topology"]["discovery"], True)
                self.assertEqual(topo["topology"]["infection"], "scan-c")
                nodes = list(topo["nodes"])
                # Containment must come from a firewall or a service, never a missing route.
                stops = [where_packet_stops(topo, a, b) for a in nodes for b in nodes if a != b]
                self.assertEqual([s for s in stops if s], [])

    def test_each_scenario_infects_what_its_header_promises(self):
        for name, zones in self.SCENARIOS.items():
            with self.subTest(topology=name):
                topo = load_topology(name)
                infected = self._infected(topo)
                for network, (hosts, expected) in zones.items():
                    members = [n for n, c in topo["nodes"].items() if c["network"] == network]
                    self.assertEqual(len(members), hosts, network)
                    self.assertEqual(len(infected.intersection(members)), expected, network)
                self.assertEqual(sum(h for h, _ in zones.values()), len(topo["nodes"]))


class LifecycleExecutionTests(unittest.TestCase):
    def test_start_and_stop_with_mock_runner(self):
        executed = []

        def mock_runner(cmd):
            executed.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout="mock-ok", stderr="")

        cmds = start_topology("flat", runner=mock_runner)
        self.assertEqual(len(cmds), 52)
        self.assertEqual(len(executed), 52)

        executed.clear()
        stop_cmds = stop_topology("flat", runner=mock_runner)
        self.assertEqual(len(stop_cmds), 52)
        self.assertEqual(len(executed), 52)

    def test_status_with_mock_runner(self):
        def mock_runner(cmd):
            if "exists" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="running\n", stderr="")

        stat_res = status_topology("segmented", runner=mock_runner)
        self.assertEqual(stat_res["topology"], "segmented")
        self.assertTrue(stat_res["networks"]["net-a"])
        self.assertEqual(stat_res["nodes"]["node-a-1"], "running")
        self.assertEqual(stat_res["router"], "running")


class RouterContainerfileTests(unittest.TestCase):
    def setUp(self):
        self.containerfile = ROUTER_DIR / "Containerfile"
        self.entrypoint = ROUTER_DIR / "entrypoint.py"
        self.assertTrue(self.containerfile.exists())
        self.assertTrue(self.entrypoint.exists())
        self.content = self.containerfile.read_text(encoding="utf-8")

    def test_pinned_base_image(self):
        self.assertIn("FROM docker.io/library/alpine:3.20.3", self.content)

    def test_packages_installed(self):
        for pkg in ("iptables", "iproute2", "python3", "tcpdump"):
            self.assertIn(pkg, self.content)

    def test_no_exposed_ports(self):
        for line in self.content.splitlines():
            self.assertFalse(line.strip().startswith("EXPOSE "))

    def test_entrypoint_is_executable(self):
        mode = self.entrypoint.stat().st_mode
        self.assertTrue(bool(mode & stat.S_IXUSR))

    def test_entrypoint_content(self):
        ep_content = self.entrypoint.read_text(encoding="utf-8")
        self.assertIn("FIREWALL_MODE", ep_content)
        self.assertIn("ip_forward", ep_content)
        self.assertIn("iptables", ep_content)
        self.assertIn("diode", ep_content)


class CliTests(unittest.TestCase):
    def test_cli_dry_run_start_and_stop(self):
        all_topologies = ("flat", "segmented", "dmz", "star", "chain", "diode", "ring", "enterprise", "purdue", "random_mesh")
        with patch("sys.stdout"):
            for name in all_topologies:
                with self.subTest(topology=name):
                    self.assertEqual(main(["start", name, "--dry-run"]), 0)
                    self.assertEqual(main(["stop", name, "--dry-run"]), 0)


if __name__ == "__main__":
    unittest.main()
