"""Unit tests for containment start/stop/reset orchestration."""

import hashlib
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from containment import reset_network, start_network, stop_network
from containment.host import isolation, orchestrator, vm

TOPOLOGIES_DIR = Path(__file__).resolve().parents[1] / "containers" / "topologies"


class OrchestratorTests(unittest.TestCase):
    """Test start, stop, and reset orchestration workflows."""

    def setUp(self):
        # Domain validation compares <emulator> with shutil.which(); pin it so
        # results don't depend on QEMU being installed on the test host.
        self.enterContext(patch("shutil.which", side_effect=lambda name: "/usr/bin/" + name))
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)

        # Set up mock base and storage directories
        self.base_image = self.root / "base.qcow2"
        self.base_image.write_bytes(b"mock base image bytes")
        self.base_receipt = self.base_image.with_suffix(".qcow2.sha256")
        self.base_receipt.write_text(
            hashlib.sha256(self.base_image.read_bytes()).hexdigest() + "\n",
            encoding="utf-8",
        )

        self.storage_dir = self.root / "project_vms"
        self.storage_dir.mkdir(parents=True)
        self.target_disk = self.storage_dir / "fedora-server.qcow2"
        self.target_disk.write_bytes(b"mock overlay bytes")

        self.config_path = self.root / "vm.toml"
        self.config_path.write_text(
            f"""
[vm]
name = "fedora-server"
memory_mb = 2048
vcpus = 2
disk_size_gb = 30
base_image_path = "{self.base_image}"
storage_dir = "{self.storage_dir}"

[preflight]
min_disk_gb = 1
""",
            encoding="utf-8",
        )

        # The libvirt bindings are not installed on CI runners; vm.py imports
        # them lazily, so provide a double instead of depending on the host.
        self.enterContext(patch.dict(sys.modules, {"libvirt": SimpleNamespace(
            libvirtError=type("libvirtError", (Exception,), {}),
            VIR_DOMAIN_XML_INACTIVE=2,
            VIR_ERR_NO_DOMAIN=42,
        )}))

        # Mock libvirt domain
        self.mock_domain = MagicMock()
        self.mock_domain.name.return_value = "fedora-server"
        self.mock_domain.isActive.return_value = True

        # Minimal isolated domain XML (0 NICs)
        self.isolated_xml = (
            "<domain type='kvm'>\n"
            "  <name>fedora-server</name>\n"
            "  <memory unit='KiB'>2097152</memory>\n"
            "  <currentMemory unit='KiB'>2097152</currentMemory>\n"
            "  <vcpu placement='static'>2</vcpu>\n"
            "  <os><type arch='x86_64' machine='pc-q35-10.2'>hvm</type><boot dev='hd'/></os>\n"
            "  <cpu mode='host-passthrough'/>\n"
            "  <devices>\n"
            "    <emulator>/usr/bin/qemu-system-x86_64</emulator>\n"
            f"    <disk type='file' device='disk'><driver name='qemu' type='qcow2'/><source file='{self.target_disk}'/><target dev='vda' bus='virtio'/></disk>\n"
            "    <serial type='pty'><target port='0'/></serial>\n"
            "    <console type='pty'><target type='serial' port='0'/></console>\n"
            "  </devices>\n"
            "</domain>"
        )
        self.mock_domain.XMLDesc.return_value = self.isolated_xml

    def tearDown(self):
        self.temp_dir.cleanup()

    # -------------------------------------------------------------------------
    # start_experiment_network tests
    # -------------------------------------------------------------------------

    def test_start_experiment_network_refuses_invalid_topology(self):
        """Must reject invalid topology selections upfront."""
        with self.assertRaises(orchestrator.OrchestrationError) as ctx:
            orchestrator.start_experiment_network(
                config_path=self.config_path,
                topology="unsupported_mesh",
            )
        self.assertIn("Invalid topology 'unsupported_mesh'", str(ctx.exception))

    @patch("containment.host.preflight.run_preflight")
    def test_start_experiment_network_refuses_when_unprovisioned(self, mock_pre):
        """Must refuse experiment startup when guest provisioning is incomplete."""
        with (
            patch.object(vm.ProjectVMManager, "get_domain", return_value=self.mock_domain),
            patch.object(vm.ProjectVMManager, "_validate_domain"),
            self.assertRaises(orchestrator.ProvisioningIncompleteError) as ctx,
        ):
            orchestrator.start_experiment_network(
                config_path=self.config_path,
                topology="flat",
                require_provisioned=True,
            )
        self.assertIn("has not completed guest provisioning", str(ctx.exception))

    @patch("containment.host.preflight.run_preflight")
    def test_start_experiment_network_fails_on_unisolated_domain(self, mock_pre):
        """Must fail closed if libvirt domain contains any network interface."""
        # Mark provisioned
        orchestrator.mark_provisioning_complete(self.target_disk, "fedora-server")

        # Unsafe domain with a bridge NIC
        unsafe_xml = self.isolated_xml.replace(
            "</devices>",
            "  <interface type='bridge'><source bridge='br0'/></interface>\n</devices>",
        )
        self.mock_domain.XMLDesc.return_value = unsafe_xml

        with (
            patch.object(vm.ProjectVMManager, "get_domain", return_value=self.mock_domain),
            self.assertRaises(isolation.IsolationError),
        ):
            orchestrator.start_experiment_network(
                config_path=self.config_path,
                topology="flat",
            )

    @patch("containment.host.preflight.run_preflight")
    def test_start_experiment_network_succeeds_when_isolated_and_provisioned(self, mock_pre):
        """Starts domain and stages topology when isolated and provisioned."""
        orchestrator.mark_provisioning_complete(self.target_disk, "fedora-server")

        runner = MagicMock()
        with (
            patch.object(vm.ProjectVMManager, "get_domain", return_value=self.mock_domain),
            patch.object(vm.ProjectVMManager, "_validate_domain"),
            patch.object(vm.ProjectVMManager, "start_vm") as mock_start,
        ):
            result = orchestrator.start_experiment_network(
                config_path=self.config_path,
                topology="segmented",
                runner=runner,
            )
            runner.assert_called_once()
            self.assertEqual(result["status"], "started")
            self.assertEqual(result["topology"], "segmented")
            self.assertTrue(result["active"])
            mock_start.assert_called_once()

            # Verify host-side topology marker was written
            marker = self.target_disk.with_suffix(".topology")
            self.assertTrue(marker.is_file())
            self.assertEqual(marker.read_text(encoding="utf-8").strip(), "segmented")

    # -------------------------------------------------------------------------
    # stage_topology_configuration tests
    # -------------------------------------------------------------------------

    def staged_command(self, topology):
        runner = MagicMock()
        orchestrator.stage_topology_configuration(self.target_disk, topology, runner=runner)
        runner.assert_called_once()
        return runner.call_args.args[0]

    def test_a_named_topology_is_uploaded_to_the_fixed_guest_path(self):
        command = self.staged_command("segmented")
        source = TOPOLOGIES_DIR / "segmented" / "topology.toml"
        self.assertEqual(command[:3], ["/usr/bin/virt-customize", "-a", str(self.target_disk)])
        self.assertIn(f"{source}:{orchestrator.GUEST_TOPOLOGY_FILE}", command)
        self.assertIn(f"/etc/containment/topology:{orchestrator.GUEST_TOPOLOGY_FILE}", command)
        self.assertEqual(self.target_disk.with_suffix(".topology").read_text().strip(), "segmented")

    def test_a_topology_path_outside_the_repository_is_uploaded_too(self):
        custom = self.root / "my topology.toml"
        custom.write_bytes((TOPOLOGIES_DIR / "flat" / "topology.toml").read_bytes())
        command = self.staged_command(str(custom))
        self.assertIn(f"{custom}:{orchestrator.GUEST_TOPOLOGY_FILE}", command)
        # The guest only ever sees the fixed path, never a host path.
        self.assertIn(f"/etc/containment/topology:{orchestrator.GUEST_TOPOLOGY_FILE}", command)

    def test_staging_fails_closed_without_virt_customize(self):
        with patch("shutil.which", return_value=None):
            with self.assertRaises(orchestrator.OrchestrationError) as ctx:
                orchestrator.stage_topology_configuration(self.target_disk, "flat", runner=MagicMock())
        self.assertIn("virt-customize", str(ctx.exception))

    def test_staging_fails_closed_when_virt_customize_fails(self):
        runner = MagicMock(side_effect=subprocess.CalledProcessError(1, "virt-customize"))
        with self.assertRaises(orchestrator.OrchestrationError) as ctx:
            orchestrator.stage_topology_configuration(self.target_disk, "flat", runner=runner)
        self.assertIsInstance(ctx.exception.__cause__, subprocess.CalledProcessError)

    def test_staging_rejects_an_invalid_topology_before_touching_the_disk(self):
        leaky = self.root / "leaky.toml"
        leaky.write_text('[networks.n]\nsubnet = "10.0.0.0/24"\ninternal = false\n', encoding="utf-8")
        runner = MagicMock()
        for bad in ("unsupported_mesh", str(leaky)):
            with self.subTest(bad=bad), self.assertRaises(orchestrator.OrchestrationError):
                orchestrator.stage_topology_configuration(self.target_disk, bad, runner=runner)
        runner.assert_not_called()
        self.assertFalse(self.target_disk.with_suffix(".topology").exists())

    # -------------------------------------------------------------------------
    # stop_experiment_network tests
    # -------------------------------------------------------------------------

    def test_stop_experiment_network_already_stopped(self):
        """Returns clean status when domain is already stopped."""
        self.mock_domain.isActive.return_value = False
        with patch.object(vm.ProjectVMManager, "get_domain", return_value=self.mock_domain):
            res = orchestrator.stop_experiment_network(config_path=self.config_path)
            self.assertEqual(res["status"], "stopped")
            self.assertFalse(res["active"])
            self.assertIn("already stopped", res["message"])

    def test_stop_experiment_network_clean_shutdown(self):
        """Clean shutdown succeeds when domain transitions to inactive within timeout."""
        # Active on initial check and in stop_vm, then becomes inactive on polling check
        self.mock_domain.isActive.side_effect = [True, True, False]
        with patch.object(vm.ProjectVMManager, "get_domain", return_value=self.mock_domain):
            res = orchestrator.stop_experiment_network(
                config_path=self.config_path,
                timeout=2.0,
                poll_interval=0.01,
            )
            self.assertEqual(res["status"], "stopped")
            self.assertFalse(res.get("forced"))
            self.mock_domain.shutdown.assert_called_once()
            self.mock_domain.destroy.assert_not_called()

    def test_stop_experiment_network_timeout_triggers_auto_destroy(self):
        """When graceful shutdown times out, automatically falls back to forced destroy."""
        self.mock_domain.isActive.return_value = True
        with patch.object(vm.ProjectVMManager, "get_domain", return_value=self.mock_domain):
            res = orchestrator.stop_experiment_network(
                config_path=self.config_path,
                timeout=0.05,
                poll_interval=0.01,
            )
            self.assertEqual(res["status"], "stopped")
            self.assertTrue(res.get("forced"))
            self.mock_domain.shutdown.assert_called_once()
            self.mock_domain.destroy.assert_called_once()

    def test_stop_experiment_network_force_flag_destroys_immediately(self):
        """Force flag (--now / -f) destroys domain without attempting graceful shutdown."""
        self.mock_domain.isActive.return_value = True
        with patch.object(vm.ProjectVMManager, "get_domain", return_value=self.mock_domain):
            res = orchestrator.stop_experiment_network(
                config_path=self.config_path,
                force=True,
            )
            self.assertEqual(res["status"], "stopped")
            self.assertTrue(res.get("forced"))
            self.mock_domain.shutdown.assert_not_called()
            self.mock_domain.destroy.assert_called_once()

    # -------------------------------------------------------------------------
    # reset_experiment_network tests
    # -------------------------------------------------------------------------

    def test_reset_experiment_network_reverts_from_gold_snapshot(self):
        """Reset reverts overlay from pristine gold snapshot and archives logs."""
        gold_disk = orchestrator.get_gold_disk_path(self.target_disk, "fedora-server")
        gold_disk.write_bytes(b"pristine gold image content")

        # Mutate target disk (simulating worm experiment execution)
        self.target_disk.write_bytes(b"modified dirty overlay bytes")

        self.mock_domain.isActive.return_value = False
        with (
            patch.object(vm.ProjectVMManager, "get_domain", return_value=self.mock_domain),
            patch.object(vm.ProjectVMManager, "_validate_image"),
        ):
            res = orchestrator.reset_experiment_network(
                config_path=self.config_path,
                archive=True,
                force=True,
            )
            self.assertEqual(res["status"], "reset")
            self.assertTrue(res["reverted_from_gold"])
            self.assertEqual(self.target_disk.read_bytes(), b"pristine gold image content")
            self.assertIsNotNone(res["archived_logs"])
            self.assertTrue(Path(res["archived_logs"]).is_dir())

    def test_reset_experiment_network_recreates_overlay_if_gold_missing(self):
        """Reset recreates overlay from base image if gold snapshot does not exist."""
        self.mock_domain.isActive.return_value = False
        with (
            patch.object(vm.ProjectVMManager, "get_domain", return_value=self.mock_domain),
            patch.object(vm.ProjectVMManager, "_validate_image"),
            patch.object(vm.ProjectVMManager, "_create_disk_image") as mock_create,
        ):
            res = orchestrator.reset_experiment_network(
                config_path=self.config_path,
                archive=False,
            )
            self.assertEqual(res["status"], "reset")
            self.assertFalse(res["reverted_from_gold"])
            mock_create.assert_called_once()

    def provision_runner(self, failing=None):
        """A runner that behaves like subprocess.run. ``podman save -o`` writes a
        synthetic archive; commands whose text contains ``failing`` exit 125."""
        calls = []

        def runner(cmd, check=False, **kwargs):
            text = " ".join(map(str, cmd))
            calls.append(text)
            if failing and failing in text:
                if check:
                    raise subprocess.CalledProcessError(125, cmd)
                return subprocess.CompletedProcess(cmd, 125)
            if cmd[:2] == ["/usr/bin/podman", "save"]:
                Path(cmd[cmd.index("-o") + 1]).write_bytes(b"synthetic image archive")
            return subprocess.CompletedProcess(cmd, 0)

        return runner, calls

    def test_auto_provision_vm_builds_images_on_the_host_then_stages_them_and_snapshots(self):
        """Images are built and confirmed on the host, saved to one archive, and
        copied into the guest before the in-guest provision runs (ADR 0004)."""
        runner, calls = self.provision_runner()
        repo = orchestrator.Path(orchestrator.__file__).resolve().parents[2]
        with (
            patch("sys.stdout"),
            patch.object(vm.ProjectVMManager, "create_and_define_vm"),
            patch.object(vm.ProjectVMManager, "get_domain", return_value=None),
        ):
            res = orchestrator.auto_provision_vm(config_path=self.config_path, runner=runner)

        self.assertEqual(res["status"], "provisioned")
        self.assertTrue(Path(res["gold_disk"]).is_file())
        self.assertTrue(Path(res["target_disk"]).with_suffix(".provisioned").is_file())
        self.assertEqual(len(calls), 6, calls)
        self.assertEqual(
            calls[0],
            f"/usr/bin/podman build -f {repo}/containers/node/Containerfile "
            f"-t experiment-node:0.1.0 -t experiment-node:latest {repo}",
        )
        self.assertEqual(
            calls[1],
            "/usr/bin/podman build -t boundary-router:0.1.0 -t boundary-router:latest "
            f"{repo}/containers/topologies/segmented/router",
        )
        self.assertEqual(calls[2], "/usr/bin/podman image exists experiment-node:latest")
        self.assertEqual(calls[3], "/usr/bin/podman image exists boundary-router:latest")
        self.assertRegex(calls[4], r"^/usr/bin/podman save -m -o \S+/images\.tar "
                                   r"experiment-node:latest boundary-router:latest$")
        archive = calls[4].split(" -o ")[1].split()[0]
        self.assertFalse(Path(archive).exists(), "the host archive must be removed afterwards")

        virt = calls[5]
        self.assertTrue(virt.startswith("/usr/bin/virt-customize"))
        self.assertIn("guest_control.py", virt)
        self.assertIn(f"--copy-in {archive}:/var/lib/containment", virt)
        self.assertIn("--chmod 0644:/var/lib/containment/images.tar", virt)
        self.assertLess(virt.index(archive), virt.index("python3 /root/guest_control.py provision"))
        for name in ("node.py", "observer.py", "experiment_names.py", "experiment_library.py", "observer_ui.html",
                     "protocol", "infections"):
            self.assertIn(f"{repo / name}:/root/", virt)

    def test_auto_provision_vm_requires_podman_on_the_host(self):
        runner, calls = self.provision_runner()
        with (
            patch("sys.stdout"),
            patch("shutil.which", side_effect=lambda name: None if name == "podman" else "/usr/bin/" + name),
            patch.object(vm.ProjectVMManager, "get_domain", return_value=None),
        ):
            with self.assertRaisesRegex(orchestrator.OrchestrationError, "[Pp]odman"):
                orchestrator.auto_provision_vm(config_path=self.config_path, runner=runner)
        self.assertEqual(calls, [])
        self.assertFalse(orchestrator.get_gold_disk_path(self.target_disk, "fedora-server").exists())

    def test_auto_provision_vm_writes_no_gold_snapshot_when_a_host_image_step_fails(self):
        for failing in ("-t experiment-node:latest", "-t boundary-router:latest",
                        "podman image exists boundary-router:latest", "podman save"):
            with self.subTest(failing=failing):
                runner, calls = self.provision_runner(failing)
                with (
                    patch("sys.stdout"),
                    patch.object(vm.ProjectVMManager, "get_domain", return_value=None),
                ):
                    with self.assertRaises(orchestrator.OrchestrationError):
                        orchestrator.auto_provision_vm(config_path=self.config_path, runner=runner)
                self.assertFalse(any("virt-customize" in c for c in calls), calls)
                self.assertFalse(orchestrator.get_gold_disk_path(self.target_disk, "fedora-server").exists())
                self.assertFalse(self.target_disk.with_suffix(".provisioned").exists())

    def test_auto_provision_vm_writes_no_gold_snapshot_when_virt_customize_fails(self):
        """A failed in-guest provision (e.g. archive missing) makes virt-customize exit
        non-zero; that disk must not become the gold snapshot, and the host archive
        is still removed."""
        runner, calls = self.provision_runner("virt-customize")
        with (
            patch("sys.stdout"),
            patch.object(vm.ProjectVMManager, "get_domain", return_value=None),
        ):
            with self.assertRaises(subprocess.CalledProcessError):
                orchestrator.auto_provision_vm(config_path=self.config_path, runner=runner)
        self.assertFalse(orchestrator.get_gold_disk_path(self.target_disk, "fedora-server").exists())
        self.assertFalse(self.target_disk.with_suffix(".provisioned").exists())
        self.assertIn("python3 /root/guest_control.py provision", calls[-1])
        archive = next(c for c in calls if "podman save" in c).split(" -o ")[1].split()[0]
        self.assertFalse(Path(archive).exists())

    def test_auto_provision_vm_refuses_while_vm_is_running(self):
        """virt-customize must never write to the disk of a running VM."""
        runner = MagicMock()
        self.mock_domain.isActive.return_value = True
        with (
            patch("sys.stdout"),
            patch("shutil.which", return_value="/usr/bin/virt-customize"),
            patch.object(vm.ProjectVMManager, "get_domain", return_value=self.mock_domain),
        ):
            with self.assertRaisesRegex(orchestrator.OrchestrationError, "is running"):
                orchestrator.auto_provision_vm(config_path=self.config_path, runner=runner)
        runner.assert_not_called()
        self.assertEqual(self.target_disk.read_bytes(), b"mock overlay bytes")

    def test_auto_provision_vm_reprovisions_from_gold_snapshot(self):
        """Re-provisioning starts from the clean gold disk, not the last run's disk."""
        gold = orchestrator.get_gold_disk_path(self.target_disk, "fedora-server")
        gold.write_bytes(b"clean gold bytes")
        self.target_disk.write_bytes(b"dirty disk after an experiment")
        seen = []
        host_runner, _ = self.provision_runner()

        def fake_runner(cmd, **kwargs):
            if not cmd[0].endswith("virt-customize"):
                return host_runner(cmd, **kwargs)
            seen.append(self.target_disk.read_bytes())
            self.target_disk.write_bytes(b"reprovisioned bytes")
            return MagicMock(returncode=0)

        self.mock_domain.isActive.return_value = False
        with (
            patch("sys.stdout"),
            patch.object(vm.ProjectVMManager, "get_domain", return_value=self.mock_domain),
        ):
            orchestrator.auto_provision_vm(config_path=self.config_path, runner=fake_runner)
        self.assertEqual(seen, [b"clean gold bytes"])
        self.assertEqual(gold.read_bytes(), b"reprovisioned bytes")

    def test_auto_provision_vm_records_inputs_so_the_new_gold_snapshot_is_current(self):
        runner, _ = self.provision_runner()
        with (
            patch("sys.stdout"),
            patch.object(vm.ProjectVMManager, "get_domain", return_value=None),
        ):
            orchestrator.auto_provision_vm(config_path=self.config_path, runner=runner)
        self.assertEqual(orchestrator.provisioning_state(self.config_path), ("current", []))

    def test_edit_during_provisioning_leaves_the_gold_snapshot_stale(self):
        """The fingerprint is taken before the slow build, so an edit made while it
        runs is not baked in and is picked up by the next `make experiment`."""
        repo = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in orchestrator.AGENT_SOURCES:
            (repo / name).write_text("code", encoding="utf-8")
        host_runner, _ = self.provision_runner()

        def runner(cmd, **kwargs):
            if "build" in cmd:
                (repo / "node.py").write_text("edited mid-build", encoding="utf-8")
            return host_runner(cmd, **kwargs)

        with (
            patch("sys.stdout"),
            patch.object(orchestrator, "REPO_ROOT", repo),
            patch.object(vm.ProjectVMManager, "get_domain", return_value=None),
        ):
            orchestrator.auto_provision_vm(config_path=self.config_path, runner=runner)
        self.assertEqual(orchestrator.provisioning_state(self.config_path, repo_root=repo), ("stale", ["node.py"]))

    def test_failed_reprovision_does_not_leave_the_old_gold_snapshot_current(self):
        """A failed provision must not keep a receipt saying the old gold matches."""
        gold = orchestrator.get_gold_disk_path(self.target_disk, "fedora-server")
        gold.write_bytes(b"old gold")
        orchestrator.save_inputs_receipt(self.target_disk, "fedora-server",
                                         orchestrator.fingerprint_inputs(orchestrator.REPO_ROOT))
        self.assertEqual(orchestrator.provisioning_state(self.config_path), ("current", []))
        runner, _ = self.provision_runner("virt-customize")
        self.mock_domain.isActive.return_value = False
        with (
            patch("sys.stdout"),
            patch.object(vm.ProjectVMManager, "get_domain", return_value=self.mock_domain),
        ):
            with self.assertRaises(subprocess.CalledProcessError):
                orchestrator.auto_provision_vm(config_path=self.config_path, runner=runner)
        self.assertEqual(orchestrator.provisioning_state(self.config_path)[0], "stale")

    def test_gold_snapshot_made_outside_auto_provision_is_stale(self):
        """The manual provisioning-mode finish and --mark-provisioned snapshot a disk
        whose baked-in code is unknown, so an old receipt must not vouch for it."""
        orchestrator.get_gold_disk_path(self.target_disk, "fedora-server").write_bytes(b"old gold")
        orchestrator.save_inputs_receipt(self.target_disk, "fedora-server",
                                         orchestrator.fingerprint_inputs(orchestrator.REPO_ROOT))
        orchestrator.mark_provisioning_complete(self.target_disk, "fedora-server", create_gold_snapshot=True)
        self.assertEqual(orchestrator.provisioning_state(self.config_path),
                         ("stale", ["(no fingerprint recorded)"]))

    def test_is_provisioned_checks_gold_snapshot_without_libvirt(self):
        self.assertFalse(orchestrator.is_provisioned(self.config_path))
        # The marker alone is not enough: reset recreates a blank disk without gold.
        orchestrator.get_provisioned_marker_path(self.target_disk, "fedora-server").write_text("{}")
        self.assertFalse(orchestrator.is_provisioned(self.config_path))
        orchestrator.get_gold_disk_path(self.target_disk, "fedora-server").write_bytes(b"gold")
        self.assertTrue(orchestrator.is_provisioned(self.config_path))

    # -------------------------------------------------------------------------
    # CLI entry point tests (start_network, stop_network, reset_network)
    # -------------------------------------------------------------------------

    def test_cli_start_network_requires_a_topology_and_lists_them(self):
        with patch("sys.stderr", new_callable=io.StringIO) as err, self.assertRaises(SystemExit) as ctx:
            start_network.main(["--config", str(self.config_path)])
        self.assertNotEqual(ctx.exception.code, 0)
        self.assertIn("--topology is required", err.getvalue())
        self.assertIn("segmented", err.getvalue())

    @patch("containment.start_network.verify_isolation")
    @patch("containment.host.orchestrator.start_experiment_network")
    def test_cli_start_network(self, mock_start, mock_verify):
        mock_verify.return_value = {"overall_passed": True, "summary": ["[PASS] Isolation verified"]}
        mock_start.return_value = {
            "vm_name": "fedora-server",
            "mode": "experiment",
            "topology": "flat",
            "isolation": {"summary": "Fully isolated (0 NICs)"},
        }
        with patch("sys.stdout", new_callable=io.StringIO):
            rc = start_network.main(["--topology", "flat", "--config", str(self.config_path)])
            self.assertEqual(rc, 0)
            mock_start.assert_called_once()
            mock_verify.assert_called_once()

    @patch("containment.host.orchestrator.stop_experiment_network")
    def test_cli_stop_network(self, mock_stop):
        mock_stop.return_value = {
            "vm_name": "fedora-server",
            "status": "stopped",
            "message": "Domain shut down cleanly.",
        }
        with patch("sys.stdout", new_callable=io.StringIO):
            rc = stop_network.main(["--timeout", "5", "--config", str(self.config_path)])
            self.assertEqual(rc, 0)
            mock_stop.assert_called_once()

    @patch("containment.host.orchestrator.reset_experiment_network")
    def test_cli_reset_network(self, mock_reset):
        mock_reset.return_value = {
            "vm_name": "fedora-server",
            "target_disk": str(self.target_disk),
            "reverted_from_gold": True,
            "gold_disk": str(self.storage_dir / "fedora-server.provisioned.qcow2"),
            "archived_logs": str(self.root / "archive"),
            "message": "Clean state restored.",
        }
        with patch("sys.stdout", new_callable=io.StringIO):
            rc = reset_network.main(["--config", str(self.config_path)])
            self.assertEqual(rc, 0)
            mock_reset.assert_called_once()

    def test_get_experiment_network_status(self):
        """get_experiment_network_status collects domain, isolation, and provisioning info."""
        self.mock_domain.isActive.return_value = True
        with patch.object(vm.ProjectVMManager, "get_domain", return_value=self.mock_domain):
            res = orchestrator.get_experiment_network_status(config_path=self.config_path)
            self.assertEqual(res["vm_name"], "fedora-server")
            self.assertTrue(res["is_active"])
            self.assertTrue(res["isolated"])
            self.assertEqual(res["configured_topology"], "flat")

    @patch("containment.host.orchestrator.get_experiment_network_status")
    def test_cli_status_flag_on_start_network(self, mock_status):
        mock_status.return_value = {
            "vm_name": "fedora-server",
            "is_active": True,
            "configured_mode": "experiment",
            "isolated": True,
            "provisioned": True,
            "configured_topology": "flat",
        }
        with patch("sys.stdout", new_callable=io.StringIO) as fake_out:
            rc = start_network.main(["--status", "--config", str(self.config_path)])
            self.assertEqual(rc, 0)
            output = fake_out.getvalue()
            self.assertIn("fedora-server", output)
            self.assertIn("YES (Active)", output)
            self.assertIn("VERIFIED (0 external NICs)", output)
            mock_status.assert_called_once()


def write_tree(root, files):
    for rel, data in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


class ProvisioningInputsTests(unittest.TestCase):
    """The fingerprint of what provisioning bakes into the gold snapshot."""

    def setUp(self):
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory()))
        write_tree(self.repo, {
            **{name: b"code" for name in orchestrator.AGENT_SOURCES if "." in name},
            "protocol/messages.py": b"proto",
            "infections/basic.py": b"infection",
            "containers/node/Containerfile": b"FROM fedora",
            "containers/topologies/manager.py": b"manager",
            "containers/topologies/flat.toml": b"[topology]",
            "containers/topologies/segmented/segmented.toml": b"[topology]",
            "containment/guest/guest_control.py": b"guest",
            "containment/host/vm.py": b"host-side, not baked in",
            "README.md": b"docs",
        })

    def test_fingerprint_covers_baked_in_files_only(self):
        fingerprint = orchestrator.fingerprint_inputs(self.repo)
        self.assertEqual(sorted(fingerprint), [
            "containers/node/Containerfile",
            "containers/topologies/manager.py",
            "containment/guest/guest_control.py",
            "experiment_library.py",
            "experiment_names.py",
            "infections/basic.py",
            "node.py",
            "observer.py",
            "observer_ui.html",
            "protocol/messages.py",
        ])
        # Known-good SHA-256 of b"code".
        self.assertEqual(fingerprint["node.py"],
                         "5694d08a2e53ffcae0c3103e5ad6f6076abd960eb1f8a56577040bc1028f702b")

    def test_fingerprint_ignores_bytecode_caches(self):
        before = orchestrator.fingerprint_inputs(self.repo)
        write_tree(self.repo, {
            "protocol/__pycache__/messages.cpython-314.pyc": b"bytecode",
            "containers/stray.pyc": b"bytecode",
        })
        self.assertEqual(orchestrator.fingerprint_inputs(self.repo), before)

    def test_fingerprint_is_stable_and_changes_on_edit(self):
        before = orchestrator.fingerprint_inputs(self.repo)
        self.assertEqual(orchestrator.fingerprint_inputs(self.repo), before)
        (self.repo / "node.py").write_bytes(b"code # comment")
        after = orchestrator.fingerprint_inputs(self.repo)
        self.assertNotEqual(after["node.py"], before["node.py"])
        self.assertEqual({k for k in after if after[k] != before[k]}, {"node.py"})

    def make_storage(self):
        storage = Path(self.enterContext(tempfile.TemporaryDirectory()))
        config = storage / "vm.toml"
        config.write_text(f"""
[vm]
name = "fedora-server"
memory_mb = 2048
vcpus = 2
disk_size_gb = 30
base_image_path = "{storage / 'base.qcow2'}"
storage_dir = "{storage}"

[preflight]
min_disk_gb = 1
""", encoding="utf-8")
        target_disk = storage / "fedora-server.qcow2"
        return config, target_disk

    def state(self, config):
        return orchestrator.provisioning_state(config, repo_root=self.repo)

    def test_provisioning_state_is_missing_without_a_gold_snapshot(self):
        config, target_disk = self.make_storage()
        orchestrator.save_inputs_receipt(target_disk, "fedora-server", orchestrator.fingerprint_inputs(self.repo))
        self.assertEqual(self.state(config), ("missing", []))

    def test_gold_snapshot_without_receipt_is_stale(self):
        """A gold snapshot provisioned before fingerprints existed is rebuilt once."""
        config, target_disk = self.make_storage()
        orchestrator.get_gold_disk_path(target_disk, "fedora-server").write_bytes(b"gold")
        self.assertEqual(self.state(config), ("stale", ["(no fingerprint recorded)"]))

    def test_gold_snapshot_with_unreadable_receipt_is_stale(self):
        config, target_disk = self.make_storage()
        orchestrator.get_gold_disk_path(target_disk, "fedora-server").write_bytes(b"gold")
        receipt = orchestrator.get_inputs_receipt_path(target_disk, "fedora-server")
        for content in ("not json", "[1, 2]", '{"files": "nope"}'):
            with self.subTest(content=content):
                receipt.write_text(content, encoding="utf-8")
                self.assertEqual(self.state(config), ("stale", ["(no fingerprint recorded)"]))

    def test_gold_snapshot_is_current_until_a_baked_in_file_changes(self):
        config, target_disk = self.make_storage()
        orchestrator.get_gold_disk_path(target_disk, "fedora-server").write_bytes(b"gold")
        orchestrator.save_inputs_receipt(target_disk, "fedora-server", orchestrator.fingerprint_inputs(self.repo))
        self.assertEqual(self.state(config), ("current", []))

        # Topology TOMLs and host-side code are not baked in.
        (self.repo / "containers/topologies/flat.toml").write_bytes(b"[topology] # edited")
        (self.repo / "containment/host/vm.py").write_bytes(b"edited")
        self.assertEqual(self.state(config), ("current", []))

        (self.repo / "node.py").write_bytes(b"edited")
        (self.repo / "infections/basic.py").unlink()
        write_tree(self.repo, {"protocol/new.py": b"new"})
        self.assertEqual(self.state(config), ("stale", ["infections/basic.py", "node.py", "protocol/new.py"]))


if __name__ == "__main__":
    unittest.main()
