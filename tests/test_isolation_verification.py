"""Unit tests for isolation verification and safety tests (Issue #14)."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from containers.topologies import manager as topo_mgr
from containment.guest import guest_control as cgc
from containment.verify_isolation import (
    audit_container_isolation,
    audit_host_traffic_leakage,
    audit_vm_xml,
    compute_xml_hash,
    verify_isolation,
)

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures"
SAFE_XML_PATH = FIXTURE_DIR / "fedora_q35_libvirt_normalized.xml"


class IsolationVerificationTests(unittest.TestCase):
    def setUp(self):
        self.safe_xml = SAFE_XML_PATH.read_text(encoding="utf-8")

    # -------------------------------------------------------------------------
    # 1. Host / Libvirt Domain XML Checks
    # -------------------------------------------------------------------------

    def test_safe_vm_xml_passes(self):
        result = audit_vm_xml(self.safe_xml)
        self.assertTrue(result["passed"])
        self.assertIsNone(result["error"])
        self.assertEqual(result["interface_count"], 0)
        self.assertEqual(result["xml_hash"], compute_xml_hash(self.safe_xml))

    def test_empty_or_whitespace_xml_fails(self):
        for empty_val in ("", "   \n\t  "):
            with self.subTest(val=empty_val):
                res = audit_vm_xml(empty_val)
                self.assertFalse(res["passed"])
                self.assertIn("empty", res["error"].lower())

    def test_unsafe_interfaces_fail(self):
        cases = [
            ("bridge", "<interface type='bridge'><source bridge='br0'/></interface>"),
            ("network", "<interface type='network'><source network='default'/></interface>"),
            ("direct", "<interface type='direct'><source dev='eth0' mode='bridge'/></interface>"),
            ("hostdev", "<interface type='hostdev' managed='yes'><source><address type='pci'/></source></interface>"),
        ]
        for nic_type, snippet in cases:
            with self.subTest(nic_type=nic_type):
                xml = self.safe_xml.replace("</devices>", f"  {snippet}\n</devices>")
                res = audit_vm_xml(xml)
                self.assertFalse(res["passed"])
                self.assertEqual(res["interface_count"], 1)
                self.assertIn(nic_type, res["error"])

    def test_xml_hash_changes_on_mutation(self):
        original_hash = compute_xml_hash(self.safe_xml)
        mutated_xml = self.safe_xml.replace("2097152", "4194304")
        self.assertNotEqual(original_hash, compute_xml_hash(mutated_xml))

    # -------------------------------------------------------------------------
    # 2. Container Isolation Checks
    # -------------------------------------------------------------------------

    def test_standard_topologies_pass_isolation(self):
        for topo in ("flat", "segmented"):
            with self.subTest(topology=topo):
                res = audit_container_isolation(topo)
                self.assertTrue(res["passed"])
                self.assertIsNone(res["error"])

    def test_container_isolation_rejects_unsafe_configurations(self):
        cases = [
            ("external_net", "internal = false", "internal=true"),
            ("host_net", "network_mode = 'host'", "host networking"),
            ("host_port", 'ports = ["8080:80"]', "publishes ports"),
        ]
        for name, snippet, expected_err in cases:
            with self.subTest(case=name), tempfile.NamedTemporaryFile("w", suffix=".toml") as tmp:
                tmp.write(f"""
[topology]
name = "test-{name}"
[networks.net1]
subnet = "10.0.99.0/24"
{"internal = true" if "internal" not in snippet else snippet}
[nodes.node1]
networks = [{{ name = "net1", ip = "10.0.99.10" }}]
{snippet if "internal" not in snippet else ""}
""")
                tmp.flush()
                res = audit_container_isolation(tmp.name)
                self.assertFalse(res["passed"])
                self.assertIn(expected_err, res["error"])

    # -------------------------------------------------------------------------
    # 3. Host Traffic Leakage Checks
    # -------------------------------------------------------------------------

    def test_host_leakage_clean_when_zero_packets(self):
        fake_runner = lambda cmd, **kw: MagicMock(returncode=0, stdout="0 packets captured\n", stderr="")
        with patch("shutil.which", return_value="/usr/sbin/tcpdump"):
            res = audit_host_traffic_leakage(runner=fake_runner)
            self.assertTrue(res["passed"])
            self.assertFalse(res["skipped"])
            self.assertEqual(res["packets_detected"], 0)

    def test_host_leakage_detects_packets(self):
        fake_runner = lambda cmd, **kw: MagicMock(returncode=0, stdout="3 packets captured\n", stderr="")
        with patch("shutil.which", return_value="/usr/sbin/tcpdump"):
            res = audit_host_traffic_leakage(runner=fake_runner)
            self.assertFalse(res["passed"])
            self.assertIn("LEAKAGE DETECTED", res["reason"])
            self.assertEqual(res["packets_detected"], 3)

    def test_host_leakage_skips_cleanly_without_tcpdump(self):
        with patch("shutil.which", return_value=None):
            res = audit_host_traffic_leakage()
            self.assertTrue(res["passed"])
            self.assertTrue(res["skipped"])
            self.assertIn("not installed", res["reason"])

    def test_host_leakage_skips_cleanly_on_permission_denied(self):
        fake_runner = lambda cmd, **kw: MagicMock(returncode=1, stdout="", stderr="Operation not permitted\n")
        with patch("shutil.which", return_value="/usr/sbin/tcpdump"):
            res = audit_host_traffic_leakage(runner=fake_runner)
            self.assertTrue(res["passed"])
            self.assertTrue(res["skipped"])
            self.assertIn("elevated", res["reason"])

    # -------------------------------------------------------------------------
    # 4. verify_isolation & Report Persistence
    # -------------------------------------------------------------------------

    def test_verify_isolation_saves_report_on_pass(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            out_file = Path(tmp_dir) / "report.json"
            report = verify_isolation(
                topology="flat",
                domain_xml=self.safe_xml,
                save_report=True,
                output_path=out_file,
                check_leakage=False,
            )
            self.assertTrue(report["overall_passed"])
            self.assertTrue(out_file.is_file())

            data = json.loads(out_file.read_text(encoding="utf-8"))
            self.assertTrue(data["overall_passed"])
            self.assertEqual(data["vm_xml"]["interface_count"], 0)

    def test_verify_isolation_fails_on_unsafe_xml(self):
        unsafe_xml = self.safe_xml.replace(
            "</devices>",
            "  <interface type='bridge'><source bridge='br0'/></interface>\n</devices>",
        )
        report = verify_isolation(
            topology="flat",
            domain_xml=unsafe_xml,
            save_report=False,
            check_leakage=False,
        )
        self.assertFalse(report["overall_passed"])
        self.assertFalse(report["vm_xml"]["passed"])

    # -------------------------------------------------------------------------
    # 5. Guest Egress Canary
    # -------------------------------------------------------------------------

    def test_guest_canary_passes_without_default_routes(self):
        with patch("containment.guest.guest_control.get_default_routes", return_value=[]):
            self.assertTrue(cgc.check_canary_unreachable("8.8.8.8"))

    def test_guest_canary_fails_if_default_route_exists(self):
        with patch("containment.guest.guest_control.get_default_routes", return_value=["eth0"]):
            with self.assertRaises(cgc.IsolationViolationError) as ctx:
                cgc.check_canary_unreachable("8.8.8.8")
            self.assertIn("Default route active", str(ctx.exception))

    def test_guest_canary_fails_if_ping_succeeds(self):
        fake_ping = lambda cmd, **kw: MagicMock(returncode=0)
        with patch("containment.guest.guest_control.get_default_routes", return_value=[]):
            with self.assertRaises(cgc.IsolationViolationError) as ctx:
                cgc.check_canary_unreachable("8.8.8.8", runner=fake_ping)
            self.assertIn("reachable via ICMP", str(ctx.exception))

    # -------------------------------------------------------------------------
    # 6. Container Topology Verification (manager.py)
    # -------------------------------------------------------------------------

    def test_topology_verify_passes_when_egress_blocked(self):
        def fake_runner(cmd):
            # ping 8.8.8.8 fails (blocked), peer ping succeeds
            return MagicMock(returncode=1 if "8.8.8.8" in cmd else 0)

        rep = topo_mgr.verify_topology("flat", runner=fake_runner)
        self.assertTrue(rep["passed"])
        self.assertTrue(any("External egress blocked" in c for c in rep["checks"]))

    def test_topology_verify_fails_when_egress_leaks(self):
        fake_runner = lambda cmd: MagicMock(returncode=0)
        rep = topo_mgr.verify_topology("flat", runner=fake_runner)
        self.assertFalse(rep["passed"])
        self.assertTrue(any("egress containment failed" in c.lower() for c in rep["checks"]))

    # -------------------------------------------------------------------------
    # 7. start_network.py Fail-Closed Enforcement
    # -------------------------------------------------------------------------

    @patch("containment.start_network.verify_isolation")
    def test_start_network_aborts_on_failed_isolation(self, mock_verify):
        mock_verify.return_value = {
            "overall_passed": False,
            "summary": ["[FAIL] Libvirt Domain: Found attached interface."],
        }
        from containment import start_network
        with patch("sys.stderr"):
            exit_code = start_network.main(["--topology", "flat"])
            self.assertEqual(exit_code, 3)

    @patch("containment.host.preflight.apply_guestfs_env")
    @patch("containment.start_network.verify_isolation")
    def test_start_network_points_libguestfs_at_a_readable_kernel(self, mock_verify, mock_env):
        mock_verify.return_value = {"overall_passed": False, "summary": []}
        from containment import start_network
        with patch("sys.stderr"):
            start_network.main(["--topology", "flat"])
        mock_env.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
