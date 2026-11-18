"""Unit tests for guest-side containment mode and isolation controls."""

import os
import subprocess
import tempfile
import unittest
import unittest.mock
from pathlib import Path
from unittest.mock import patch

from containment.guest import guest_control as cgc


class GuestControlTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.mode_file = self.root / "etc" / "containment" / "mode"
        self.proc_route = self.root / "proc" / "net" / "route"
        self.sys_net = self.root / "sys" / "class" / "net"

        self.mode_file.parent.mkdir(parents=True)
        self.proc_route.parent.mkdir(parents=True)
        self.sys_net.mkdir(parents=True)

        # Set up clean routing table (no default routes)
        self.proc_route.write_text("Iface\tDestination\tGateway\tFlags\n", encoding="utf-8")

        # Set up clean network interfaces (only loopback)
        lo_dir = self.sys_net / "lo"
        lo_dir.mkdir()
        (lo_dir / "operstate").write_text("unknown\n", encoding="utf-8")

        # Configure environment variables
        self.topo_file = self.mode_file.parent / "topology"
        self.env_patcher = patch.dict(os.environ, {
            "CONTAINMENT_MODE_FILE": str(self.mode_file),
            "CONTAINMENT_TOPOLOGY_FILE": str(self.topo_file),
            "PROC_NET_ROUTE": str(self.proc_route),
            "SYS_CLASS_NET": str(self.sys_net),
        })
        self.env_patcher.start()

    def tearDown(self):
        self.env_patcher.stop()
        self.temp_dir.cleanup()

    def test_default_mode_is_provisioning_when_file_missing(self):
        if self.mode_file.exists():
            self.mode_file.unlink()
        self.assertEqual(cgc.get_current_mode(), cgc.MODE_PROVISIONING)

    def test_get_mode_reads_mode_file(self):
        self.mode_file.write_text("experiment\n", encoding="utf-8")
        self.assertEqual(cgc.get_current_mode(), cgc.MODE_EXPERIMENT)

        self.mode_file.write_text("provisioning\n", encoding="utf-8")
        self.assertEqual(cgc.get_current_mode(), cgc.MODE_PROVISIONING)

    def test_invalid_mode_in_file_fails_closed_to_provisioning(self):
        self.mode_file.write_text("corrupted_mode\n", encoding="utf-8")
        self.assertEqual(cgc.get_current_mode(), cgc.MODE_PROVISIONING)

    def test_set_mode_provisioning_succeeds(self):
        cgc.set_mode(cgc.MODE_PROVISIONING)
        self.assertEqual(self.mode_file.read_text(encoding="utf-8").strip(), cgc.MODE_PROVISIONING)

    def test_set_mode_invalid_raises_containment_error(self):
        with self.assertRaises(cgc.ContainmentError):
            cgc.set_mode("invalid_mode")

    def test_check_experiment_isolation_fails_in_provisioning_mode(self):
        self.mode_file.write_text("provisioning\n", encoding="utf-8")
        with self.assertRaises(cgc.IsolationViolationError):
            cgc.check_experiment_isolation()

    def test_check_experiment_isolation_fails_if_default_route_present(self):
        self.mode_file.write_text("experiment\n", encoding="utf-8")
        # Add default route: Destination 00000000
        self.proc_route.write_text(
            "Iface\tDestination\tGateway\tFlags\n"
            "eth0\t00000000\t0102A8C0\t0003\n",
            encoding="utf-8"
        )
        with self.assertRaises(cgc.IsolationViolationError) as ctx:
            cgc.check_experiment_isolation()
        self.assertIn("External default route detected", str(ctx.exception))

    def test_check_experiment_isolation_fails_if_active_external_interface_present(self):
        self.mode_file.write_text("experiment\n", encoding="utf-8")
        eth0 = self.sys_net / "eth0"
        eth0.mkdir()
        (eth0 / "operstate").write_text("up\n", encoding="utf-8")

        with self.assertRaises(cgc.IsolationViolationError) as ctx:
            cgc.check_experiment_isolation()
        self.assertIn("Active external interface(s) detected", str(ctx.exception))

    def test_check_experiment_isolation_passes_when_isolated(self):
        self.mode_file.write_text("experiment\n", encoding="utf-8")
        # Container interface podman0 is allowed
        podman0 = self.sys_net / "podman0"
        podman0.mkdir()
        (podman0 / "operstate").write_text("up\n", encoding="utf-8")

        result = cgc.check_experiment_isolation()
        self.assertEqual(result["status"], "isolated")
        self.assertEqual(result["mode"], cgc.MODE_EXPERIMENT)

    def test_set_mode_experiment_fails_if_external_route_present(self):
        self.proc_route.write_text(
            "Iface\tDestination\tGateway\tFlags\n"
            "eth0\t00000000\t0102A8C0\t0003\n",
            encoding="utf-8"
        )
        with self.assertRaises(cgc.IsolationViolationError):
            cgc.set_mode(cgc.MODE_EXPERIMENT)
        # Verify mode was not set to experiment
        if self.mode_file.exists():
            self.assertNotEqual(self.mode_file.read_text(encoding="utf-8").strip(), cgc.MODE_EXPERIMENT)

    def test_set_mode_experiment_succeeds_when_isolated(self):
        cgc.set_mode(cgc.MODE_EXPERIMENT)
        self.assertEqual(self.mode_file.read_text(encoding="utf-8").strip(), cgc.MODE_EXPERIMENT)

    def test_get_status_reports_accurate_state(self):
        self.mode_file.write_text("experiment\n", encoding="utf-8")
        status = cgc.get_status()
        self.assertEqual(status["mode"], "experiment")
        self.assertTrue(status["isolated"])
        self.assertEqual(status["default_routes"], [])
        self.assertIn("lo", status["interfaces"])

    def test_main_cli_get_mode(self):
        self.mode_file.write_text("experiment\n", encoding="utf-8")
        with patch("sys.stdout"):
            exit_code = cgc.main(["get-mode"])
            self.assertEqual(exit_code, 0)

    def test_main_cli_set_mode(self):
        with patch("sys.stdout"):
            exit_code = cgc.main(["set-mode", "provisioning"])
            self.assertEqual(exit_code, 0)
            self.assertEqual(self.mode_file.read_text(encoding="utf-8").strip(), "provisioning")

    def test_main_cli_check_experiment_mode_fail(self):
        self.mode_file.write_text("provisioning\n", encoding="utf-8")
        with patch("sys.stderr"):
            exit_code = cgc.main(["check-experiment-mode"])
            self.assertEqual(exit_code, 1)

    def test_get_configured_topology_defaults_to_flat(self):
        topo = cgc.get_configured_topology()
        self.assertEqual(topo, "flat")

    def test_get_configured_topology_reads_file(self):
        topo_file = self.mode_file.parent / "topology"
        topo_file.write_text("segmented\n", encoding="utf-8")
        with patch.dict(os.environ, {"CONTAINMENT_TOPOLOGY_FILE": str(topo_file)}):
            self.assertEqual(cgc.get_configured_topology(), "segmented")

    @patch("subprocess.run")
    def test_start_experiment_topology_invokes_manager(self, mock_run):
        mock_run.return_value.returncode = 0
        self.mode_file.write_text("experiment\n", encoding="utf-8")
        topo_file = self.mode_file.parent / "topology"
        topo_file.write_text("flat\n", encoding="utf-8")
        with (
            patch.dict(os.environ, {"CONTAINMENT_TOPOLOGY_FILE": str(topo_file)}),
            patch("containment.guest.guest_control.get_default_routes", return_value=[]),
            patch("containment.guest.guest_control.get_network_interfaces", return_value=[{"name": "lo", "is_external": False, "operstate": "up"}]),
        ):
            exit_code = cgc.start_experiment_topology()
            self.assertEqual(exit_code, 0)
            mock_run.assert_called_once()
            cmd = mock_run.call_args[0][0]
            self.assertTrue(any("start" in str(arg) for arg in cmd))
            self.assertTrue(any("flat" in str(arg) for arg in cmd))

    def test_provision_guest_executes_package_install_and_initializes_mode(self):
        """provision_guest executes configuration commands and sets mode to experiment."""
        executed_cmds = []

        def fake_runner(cmd, **kwargs):
            executed_cmds.append(cmd)

        image_archive = self.root / "images.tar"
        image_archive.write_bytes(b"synthetic image archive")
        with (
            patch("sys.stdout"),
            patch("shutil.which") as mock_which,
            patch.object(cgc, "GUEST_PROJECT_DIR", self.root / "project"),
            patch.object(cgc, "IMAGE_ARCHIVE", image_archive),
        ):
            mock_which.side_effect = lambda binary: f"/usr/bin/{binary}" if binary in ("dnf", "podman", "useradd", "chown", "loginctl") else None
            cgc.provision_guest(
                images_to_cache=["alpine:latest"],
                archives_to_load=["/tmp/test.tar"],
                runner=fake_runner,
            )

        self.assertEqual(self.mode_file.read_text(encoding="utf-8").strip(), "experiment")
        self.assertEqual(self.topo_file.read_text(encoding="utf-8").strip(), "flat")
        self.assertTrue(any("dnf" in cmd[0] for cmd in executed_cmds))
        self.assertTrue(any("useradd" in cmd[0] for cmd in executed_cmds))
        self.assertTrue(any("alpine:latest" in str(arg) for cmd in executed_cmds for arg in cmd))
        self.assertTrue(any("/tmp/test.tar" in str(arg) for cmd in executed_cmds for arg in cmd))

    def provision_into(self, project_dir, which=("podman", "chown", "systemctl"), archive=True):
        executed = []
        image_archive = self.root / "var" / "lib" / "containment" / "images.tar"
        if archive:
            image_archive.parent.mkdir(parents=True, exist_ok=True)
            image_archive.write_bytes(b"synthetic image archive")
        with (
            patch("sys.stdout"),
            patch("shutil.which", side_effect=lambda b: f"/usr/bin/{b}" if b in which else None),
            patch.object(cgc, "GUEST_PROJECT_DIR", project_dir),
            patch.object(cgc, "IMAGE_ARCHIVE", image_archive),
        ):
            cgc.provision_guest(runner=lambda cmd, **kwargs: executed.append(cmd))
        return executed

    def test_provision_copies_the_project_into_the_guest(self):
        """The topology manager runs from the guest's copy of the project."""
        project = self.root / "home" / "experiment" / "project"
        self.provision_into(project)
        for item in ("node.py", "observer.py", "experiment_names.py", "experiment_library.py", "observer_ui.html",
                     "protocol/validation.py",
                     "infections/flood.c", "containers/node/Containerfile",
                     "containers/topologies/manager.py"):
            self.assertTrue((project / item).is_file(), f"{item} was not copied")
        self.assertFalse(any(part.startswith("__pycache__") for path in project.rglob("*") for part in path.parts))

    def test_provision_never_builds_images_in_the_appliance(self):
        """Rootless Podman cannot build in virt-customize's chroot (ADR 0004)."""
        executed = self.provision_into(self.root / "project")
        podman = [" ".join(map(str, cmd)) for cmd in executed if "podman" in " ".join(map(str, cmd))]
        self.assertEqual(podman, [])
        self.assertEqual(self.mode_file.read_text(encoding="utf-8").strip(), "experiment")

    def test_provision_fails_when_the_image_archive_is_missing(self):
        with self.assertRaises(cgc.ContainmentError) as ctx:
            self.provision_into(self.root / "project", archive=False)
        self.assertIn("images.tar", str(ctx.exception))
        self.assertFalse(self.mode_file.exists(), "a disk without images must not be marked experiment")

    def test_provision_enables_the_experiment_service_last(self):
        """A provisioned VM must run its experiment at boot with no person logging in."""
        executed = self.provision_into(self.root / "project")
        systemctl = [cmd for cmd in executed if cmd[0] == "systemctl"]
        self.assertEqual(systemctl[-1], ["systemctl", "enable", "containment-experiment.service"])

    def test_provision_fails_when_podman_is_unavailable(self):
        with self.assertRaises(cgc.ContainmentError):
            self.provision_into(self.root / "project", which=("chown", "systemctl"))

    def test_provision_fails_when_messaging_code_is_missing(self):
        incomplete = self.root / "src"
        (incomplete / "containers" / "node").mkdir(parents=True)
        (incomplete / "containers" / "node" / "Containerfile").write_text("FROM scratch\n")
        with patch.object(cgc, "CONTAINER_SOURCE_CANDIDATES", [incomplete / "containers"]):
            with self.assertRaises(cgc.ContainmentError) as ctx:
                self.provision_into(self.root / "project")
        self.assertIn("node.py", str(ctx.exception))

    def isolated(self):
        self.mode_file.write_text("experiment\n", encoding="utf-8")
        self.topo_file.write_text("segmented\n", encoding="utf-8")
        return (
            patch("containment.guest.guest_control.get_default_routes", return_value=[]),
            patch("containment.guest.guest_control.get_network_interfaces",
                  return_value=[{"name": "lo", "is_external": False, "operstate": "up"}]),
        )

    def test_run_experiment_loads_images_then_runs_the_topology_then_powers_off(self):
        calls = []
        routes, interfaces = self.isolated()
        with routes, interfaces:
            code = cgc.run_experiment(
                runner=lambda cmd, **kwargs: calls.append(" ".join(map(str, cmd))) or unittest.mock.Mock(returncode=0),
                power_off=lambda: calls.append("power_off"),
            )
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 5, calls)
        self.assertEqual(calls[0], "su - experiment -c podman load -i /var/lib/containment/images.tar")
        self.assertEqual(calls[1], "su - experiment -c podman image exists experiment-node:latest")
        self.assertEqual(calls[2], "su - experiment -c podman image exists boundary-router:latest")
        self.assertIn("manager.py run segmented", calls[3])
        self.assertEqual(calls[4], "power_off")

    def test_run_experiment_never_launches_containers_when_images_fail_to_load(self):
        for failing in ("podman load", "podman image exists experiment-node:latest",
                        "podman image exists boundary-router:latest"):
            with self.subTest(failing=failing):
                launched, powered = [], []

                def runner(cmd, check=False, **kwargs):
                    text = " ".join(map(str, cmd))
                    if failing in text:
                        if check:
                            raise subprocess.CalledProcessError(125, cmd)
                        return subprocess.CompletedProcess(cmd, 125)
                    if "manager.py" in text:
                        launched.append(cmd)
                    return subprocess.CompletedProcess(cmd, 0)

                routes, interfaces = self.isolated()
                with routes, interfaces, patch("sys.stderr") as stderr:
                    code = cgc.run_experiment(runner=runner, power_off=lambda: powered.append(True))
                self.assertNotEqual(code, 0)
                self.assertEqual(launched, [])
                self.assertEqual(powered, [True])
                written = "".join(c.args[0] for c in stderr.write.call_args_list)
                self.assertIn("Experiment did not run", written)

    def test_run_experiment_powers_off_when_the_run_fails(self):
        for failure in (unittest.mock.Mock(returncode=3), OSError("podman is gone")):
            with self.subTest(failure=failure):
                powered = []

                def runner(cmd, **kwargs):
                    if isinstance(failure, Exception):
                        raise failure
                    return failure

                routes, interfaces = self.isolated()
                with routes, interfaces, patch("sys.stderr"):
                    code = cgc.run_experiment(runner=runner, power_off=lambda: powered.append(True))
                self.assertNotEqual(code, 0)
                self.assertEqual(powered, [True])

    def test_run_experiment_never_launches_containers_when_not_isolated(self):
        self.mode_file.write_text("experiment\n", encoding="utf-8")
        launched, powered = [], []
        with (
            patch("containment.guest.guest_control.get_default_routes", return_value=["eth0"]),
            patch("sys.stderr"),
        ):
            code = cgc.run_experiment(
                runner=lambda cmd, **kwargs: launched.append(cmd),
                power_off=lambda: powered.append(True),
            )
        self.assertNotEqual(code, 0)
        self.assertEqual(launched, [])
        self.assertEqual(powered, [True])

    def test_main_run_experiment_dispatches(self):
        with patch.object(cgc, "run_experiment", return_value=3) as run:
            self.assertEqual(cgc.main(["run-experiment"]), 3)
        run.assert_called_once_with()

    def test_service_unit_runs_the_whole_experiment_after_the_isolation_gate(self):
        unit = (Path(cgc.__file__).parent / "containment-experiment.service").read_text()
        self.assertIn("ExecStartPre=/usr/local/bin/guest-control check-experiment-mode", unit)
        self.assertIn("ExecStart=/usr/local/bin/guest-control run-experiment", unit)

    @patch("containment.guest.guest_control.provision_guest")
    def test_main_provision_subcommand_dispatches(self, mock_prov):
        exit_code = cgc.main(["provision", "--cache-image", "alpine:latest"])
        self.assertEqual(exit_code, 0)
        mock_prov.assert_called_once_with(images_to_cache=["alpine:latest"], archives_to_load=[])

    @patch("containment.guest.guest_control.provision_guest",
           side_effect=cgc.ContainmentError("Image experiment-node:latest is missing"))
    def test_main_provision_exits_nonzero_so_virt_customize_aborts(self, _prov):
        with patch("sys.stderr"):
            self.assertEqual(cgc.main(["provision"]), 1)


if __name__ == "__main__":
    unittest.main()
