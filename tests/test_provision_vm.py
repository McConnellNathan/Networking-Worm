"""Tests for the provision_vm.py CLI. The orchestrator is mocked; no VM is touched."""

import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from containment import provision_vm
from containment.host import orchestrator, preflight


class ProvisionVmCliTests(unittest.TestCase):
    def setUp(self):
        self.experiments = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = self.enterContext(
            patch.object(orchestrator, "provisioning_state", return_value=("missing", []))
        )
        self.provision = self.enterContext(
            patch.object(
                orchestrator,
                "auto_provision_vm",
                return_value={"message": "Automated guest provisioning complete."},
            )
        )
        self.guestfs_env = self.enterContext(patch.object(preflight, "apply_guestfs_env"))

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = provision_vm.main([*args, "--experiments-dir", str(self.experiments)])
        return code, out.getvalue(), err.getvalue()

    def test_check_reports_state_without_provisioning(self):
        for state, expected in ((("current", []), 0), (("missing", []), 1), (("stale", ["node.py"]), 1)):
            with self.subTest(state=state):
                self.state.return_value = state
                code, _, _ = self.run_cli("--check")
                self.assertEqual(code, expected)
        self.provision.assert_not_called()

    def test_check_names_what_changed_in_a_stale_gold_snapshot(self):
        changed = [f"protocol/m{i:02}.py" for i in range(12)]
        self.state.return_value = ("stale", ["node.py", *changed])
        code, out, _ = self.run_cli("--check")
        self.assertEqual(code, 1)
        self.assertIn("[STALE] Gold snapshot is out of date", out)
        self.assertIn("node.py", out)
        self.assertIn("protocol/m08.py", out)
        self.assertNotIn("protocol/m09.py", out)  # capped at the first 10
        self.assertIn("and 3 more", out)

    def test_default_always_provisions(self):
        self.state.return_value = ("current", [])
        code, out, _ = self.run_cli()
        self.assertEqual(code, 0)
        self.provision.assert_called_once()
        self.assertIn("complete", out)

    def test_points_libguestfs_at_a_readable_kernel_before_provisioning(self):
        order = []
        self.guestfs_env.side_effect = lambda: order.append("env")
        self.provision.side_effect = lambda **_: order.append("provision") or {"message": "done"}
        code, _, _ = self.run_cli()
        self.assertEqual(code, 0)
        self.assertEqual(order, ["env", "provision"])

    def test_if_needed_skips_when_gold_snapshot_is_current(self):
        self.state.return_value = ("current", [])
        code, out, _ = self.run_cli("--if-needed")
        self.assertEqual(code, 0)
        self.provision.assert_not_called()
        self.assertIn("already provisioned", out)

    def test_if_needed_provisions_when_gold_snapshot_missing_or_stale(self):
        for state in (("missing", []), ("stale", ["node.py"])):
            with self.subTest(state=state):
                self.provision.reset_mock()
                self.state.return_value = state
                code, _, _ = self.run_cli("--if-needed")
                self.assertEqual(code, 0)
                self.provision.assert_called_once()

    def test_if_needed_still_refuses_while_results_are_unsynced(self):
        self.state.return_value = ("stale", ["node.py"])
        (self.experiments / "unsynced.json").write_text("{}")
        code, _, err = self.run_cli("--if-needed")
        self.assertEqual(code, 1)
        self.assertIn("--sync-only", err)
        self.provision.assert_not_called()

    def test_refuses_while_experiment_results_are_unsynced(self):
        # Provisioning rewrites the VM disk that still holds those results.
        (self.experiments / "unsynced.json").write_text("{}")
        code, _, err = self.run_cli()
        self.assertEqual(code, 1)
        self.assertIn("--sync-only", err)
        self.provision.assert_not_called()

    def test_orchestration_failure_is_reported_with_nonzero_exit(self):
        self.provision.side_effect = orchestrator.OrchestrationError("VM is running")
        code, _, err = self.run_cli()
        self.assertEqual(code, 1)
        self.assertIn("VM is running", err)

    def test_failed_customization_is_reported_without_traceback(self):
        import subprocess
        self.provision.side_effect = subprocess.CalledProcessError(1, ["virt-customize", "-a", "disk"])
        code, _, err = self.run_cli()
        self.assertEqual(code, 1)
        self.assertIn("virt-customize exited with status 1", err)


if __name__ == "__main__":
    unittest.main()
