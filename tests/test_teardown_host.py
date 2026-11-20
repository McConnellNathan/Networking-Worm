"""Tests for teardown_host.py (`make clean` / `make uninstall`).

Every command goes through an injected fake runner that only records it, so no
sudo, virsh, podman or package manager is ever run and no host file is touched.
"""

import io
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from containment.host import orchestrator, setup_host, teardown_host
from containment.run_experiment import UNSYNCED_MARKER


class FakeHost:
    """Answers the read-only queries teardown makes and records every command."""

    def __init__(self, *, domains=(), domstate="running", images=(), units=(),
                 groups=("wheel",), installed=(), fail=(), networks=("default",)):
        self.domains, self.domstate = list(domains), domstate
        self.images, self.units = set(images), set(units)
        self.groups, self.installed, self.fail = groups, set(installed), fail
        self.networks = set(networks)
        self.calls = []

    def __call__(self, cmd, check=False, capture_output=False, text=False):
        cmd = [c.removeprefix("/usr/bin/") for c in cmd]  # which() resolves to /usr/bin
        self.calls.append(cmd)
        argv = cmd[1:] if cmd[0] == "sudo" else cmd
        tool, args = Path(argv[0]).name, argv[1:]
        out, code = "", 0
        if tool == "virsh" and "list" in args:
            out = "\n".join(self.domains) + "\n"
        elif tool == "virsh" and "net-info" in args:
            code = 0 if args[-1] in self.networks else 1
        elif tool == "virsh" and "domstate" in args:
            out = self.domstate + "\n"
        elif tool == "podman" and args[:2] == ["image", "exists"]:
            code = 0 if args[2] in self.images else 1
        elif tool == "systemctl" and args[0] == "list-unit-files":
            out = "".join(f"{u} enabled enabled\n" for u in args if u in self.units)
        elif tool == "id":
            out = " ".join(self.groups) + "\n"
        elif tool in ("rpm", "dpkg-query") or (tool == "pacman" and args[0] == "-Q"):
            code = 0 if args[-1] in self.installed else 1
        if any(word in cmd for word in self.fail):
            code = 1
        if check and code:
            raise subprocess.CalledProcessError(code, cmd)
        return subprocess.CompletedProcess(cmd, code, stdout=out, stderr="")

    def ran(self, *prefix):
        return [c for c in self.calls if c[:len(prefix)] == list(prefix)]


class TeardownTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.images_dir = self.tmp / "var" / "lib" / "libvirt" / "images"
        self.storage = self.images_dir / "project_vms"
        self.base = self.images_dir / "base.qcow2"
        self.experiments = self.tmp / "experiments"
        self.write_config(self.storage)
        self.enterContext(patch.object(teardown_host.os, "geteuid", return_value=1000))
        self.enterContext(patch.dict(teardown_host.os.environ,
                                     {"HOST_KERNEL_POSTINST_DIR": str(self.tmp / "postinst.d")}))

    def write_config(self, storage):
        self.config = self.tmp / "vm.toml"
        self.config.write_text(
            "[vm]\nname = \"fedora-server\"\nmemory_mb = 4096\nvcpus = 2\ndisk_size_gb = 30\n"
            f"base_image_path = \"{self.base}\"\nstorage_dir = \"{storage}\"\n",
            encoding="utf-8",
        )

    def make_setup_artifacts(self):
        self.storage.mkdir(parents=True)
        (self.storage / "fedora-server.provisioned.qcow2").write_bytes(b"gold")
        self.base.write_bytes(b"base")
        Path(str(self.base) + ".sha256").write_text("0" * 64 + "\n")

    def run_cli(self, host, *args, answer="y", tty=True, pkg_manager="dnf"):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = teardown_host.main(
                ["--config", str(self.config), "--experiments-dir", str(self.experiments), *args],
                runner=host,
                which=lambda tool: f"/usr/bin/{tool}",
                prompt=lambda _text: answer,
                isatty=lambda: tty,
                pkg_manager=lambda: pkg_manager,
                user="alice",
            )
        return code, out.getvalue(), err.getvalue()

    # make clean

    def test_clean_removes_domain_vm_files_base_image_and_podman_images(self):
        self.make_setup_artifacts()
        host = FakeHost(domains=["other-vm", "fedora-server"], images=orchestrator.HOST_IMAGE_TAGS)

        code, out, _ = self.run_cli(host)

        self.assertEqual(code, 0, out)
        self.assertTrue(host.ran("sudo", "virsh", "-c", "qemu:///system", "destroy", "fedora-server"))
        self.assertTrue(host.ran("sudo", "virsh", "-c", "qemu:///system", "undefine", "fedora-server"))
        self.assertIn(["sudo", "rm", "-rf", "--", str(self.storage)], host.calls)
        self.assertIn(["sudo", "rm", "-f", "--", str(self.base), str(self.base) + ".sha256"], host.calls)
        self.assertIn(["podman", "rmi", *orchestrator.HOST_IMAGE_TAGS], host.calls)
        # Nothing system-wide, and nothing about other VMs.
        for tool in ("dnf", "gpasswd", "systemctl"):
            self.assertFalse([c for c in host.calls if tool in c], tool)
        self.assertFalse([c for c in host.calls if "other-vm" in c])
        self.assertIn("[CLEAN]", out)

    def test_clean_leaves_a_shut_off_domain_alone_before_undefining(self):
        host = FakeHost(domains=["fedora-server"], domstate="shut off")
        code, _, _ = self.run_cli(host)
        self.assertEqual(code, 0)
        self.assertFalse(host.ran("sudo", "virsh", "-c", "qemu:///system", "destroy", "fedora-server"))
        self.assertTrue(host.ran("sudo", "virsh", "-c", "qemu:///system", "undefine", "fedora-server"))

    def test_clean_on_a_clean_host_changes_nothing_and_succeeds(self):
        host = FakeHost()
        code, out, _ = self.run_cli(host)
        self.assertEqual(code, 0, out)
        for verb in ("destroy", "undefine", "rm", "rmi"):
            self.assertFalse([c for c in host.calls if verb in c], verb)

    def test_clean_never_touches_the_experiments_results(self):
        self.experiments.mkdir()
        (self.experiments / "library.sqlite").write_bytes(b"results")
        host = FakeHost()
        self.run_cli(host)
        self.assertTrue((self.experiments / "library.sqlite").is_file())
        self.assertFalse([c for c in host.calls if str(self.experiments) in " ".join(c)])

    # Refusals: nothing runs at all.

    def test_unsynced_results_block_clean_unless_forced(self):
        self.experiments.mkdir()
        (self.experiments / UNSYNCED_MARKER).write_text("{}")
        host = FakeHost(domains=["fedora-server"])

        code, _, err = self.run_cli(host)
        self.assertEqual(code, 1)
        self.assertEqual(host.calls, [])
        self.assertIn("--sync-only", err)

        code, _, _ = self.run_cli(host, "--force")
        self.assertEqual(code, 0)
        self.assertTrue(host.ran("sudo", "virsh", "-c", "qemu:///system", "undefine", "fedora-server"))

    def test_refuses_a_storage_dir_that_holds_the_base_image_directory(self):
        # storage_dir == the shared libvirt images dir would rm -rf other VMs' disks.
        self.write_config(self.images_dir)
        host = FakeHost()
        code, _, err = self.run_cli(host)
        self.assertEqual(code, 1)
        self.assertEqual(host.calls, [])
        self.assertIn("storage_dir", err)

    def test_refuses_a_shallow_storage_dir(self):
        self.write_config(Path("/var/lib"))
        host = FakeHost()
        code, _, _ = self.run_cli(host)
        self.assertEqual(code, 1)
        self.assertEqual(host.calls, [])

    def test_declining_the_prompt_runs_nothing(self):
        host = FakeHost(domains=["fedora-server"])
        code, out, _ = self.run_cli(host, answer="n")
        self.assertEqual(code, 1)
        self.assertEqual(host.calls, [])
        self.assertIn(str(self.storage), out)  # the plan was shown

    def test_without_a_terminal_requires_yes(self):
        host = FakeHost(domains=["fedora-server"])
        code, _, err = self.run_cli(host, tty=False)
        self.assertEqual(code, 1)
        self.assertEqual(host.calls, [])
        self.assertIn("YES=1", err)

        code, _, _ = self.run_cli(host, "--yes", tty=False)
        self.assertEqual(code, 0)

    def test_refuses_to_run_as_root(self):
        with patch.object(teardown_host.os, "geteuid", return_value=0):
            code, _, _ = self.run_cli(FakeHost())
        self.assertEqual(code, 1)

    def test_a_failed_step_does_not_stop_later_steps_but_fails_the_run(self):
        self.make_setup_artifacts()
        host = FakeHost(domains=["fedora-server"], images=orchestrator.HOST_IMAGE_TAGS,
                        fail=("undefine",))
        code, out, err = self.run_cli(host)
        self.assertEqual(code, 1)
        self.assertIn(["podman", "rmi", *orchestrator.HOST_IMAGE_TAGS], host.calls)
        self.assertNotIn("[CLEAN]", out)
        self.assertIn("libvirt domain", err)

    # make uninstall

    def test_uninstall_reverts_system_changes_on_fedora(self):
        host = FakeHost(
            units=("virtqemud.socket", "virtlogd.socket"),
            groups=("wheel", "libvirt", "kvm"),
            installed=("qemu-kvm", "libvirt-daemon-kvm", "curl", "podman"),
        )
        code, out, _ = self.run_cli(host, "--uninstall", answer="uninstall")

        self.assertEqual(code, 0, out)
        self.assertIn(["sudo", "systemctl", "disable", "--now", "virtqemud.socket", "virtlogd.socket"],
                      host.calls)
        self.assertIn(["sudo", "gpasswd", "-d", "alice", "libvirt"], host.calls)
        self.assertIn(["sudo", "gpasswd", "-d", "alice", "kvm"], host.calls)
        # Only installed packages, never podman or curl; dnf shows its own prompt.
        self.assertIn(["sudo", "dnf", "remove", "qemu-kvm", "libvirt-daemon-kvm"], host.calls)

    def test_uninstall_with_yes_passes_yes_to_the_package_manager(self):
        host = FakeHost(installed=("qemu-kvm",))
        code, _, _ = self.run_cli(host, "--uninstall", "--yes", tty=False)
        self.assertEqual(code, 0)
        self.assertIn(["sudo", "dnf", "remove", "-y", "qemu-kvm"], host.calls)

    def test_uninstall_needs_the_word_uninstall_to_confirm(self):
        host = FakeHost(installed=("qemu-kvm",))
        code, _, _ = self.run_cli(host, "--uninstall", answer="y")
        self.assertEqual(code, 1)
        self.assertEqual(host.calls, [])

    def test_uninstall_on_ubuntu_removes_the_kernel_hook(self):
        hook = self.tmp / "postinst.d" / setup_host.KERNEL_HOOK_NAME
        hook.parent.mkdir()
        hook.write_text("#!/bin/sh\n")
        host = FakeHost(installed=("qemu-utils",), units=("libvirtd",))

        code, _, _ = self.run_cli(host, "--uninstall", answer="uninstall", pkg_manager="apt-get")

        self.assertEqual(code, 0)
        self.assertIn(["sudo", "rm", "-f", "--", str(hook)], host.calls)
        self.assertIn(["sudo", "systemctl", "disable", "--now", "libvirtd"], host.calls)
        self.assertIn(["sudo", "apt-get", "remove", "--autoremove", "qemu-utils"], host.calls)

    def test_uninstall_on_an_already_uninstalled_host_succeeds(self):
        host = FakeHost()
        code, out, _ = self.run_cli(host, "--uninstall", answer="uninstall")
        self.assertEqual(code, 0, out)
        for tool in ("gpasswd", "dnf"):
            self.assertFalse(host.ran("sudo", tool), tool)


    # Arch / CachyOS and the provisioning network

    def write_autostart_marker(self, network="default"):
        self.storage.mkdir(parents=True, exist_ok=True)
        (self.storage / setup_host.AUTOSTART_MARKER).write_text(network + "\n")

    def test_uninstall_on_arch_removes_only_installed_packages_with_pacman(self):
        host = FakeHost(installed=("libvirt", "dnsmasq", "curl", "podman"),
                        units=("virtnetworkd.socket",))
        code, out, _ = self.run_cli(host, "--uninstall", answer="uninstall", pkg_manager="pacman")
        self.assertEqual(code, 0, out)
        self.assertIn(["pacman", "-Q", "libvirt-python"], host.calls)
        # pacman shows what -Rns would remove and asks; curl and podman stay.
        self.assertIn(["sudo", "pacman", "-Rns", "libvirt", "dnsmasq"], host.calls)
        self.assertIn(["sudo", "systemctl", "disable", "--now", "virtnetworkd.socket"], host.calls)

    def test_uninstall_on_arch_with_yes_passes_noconfirm(self):
        host = FakeHost(installed=("libvirt",))
        code, _, _ = self.run_cli(host, "--uninstall", "--yes", tty=False, pkg_manager="pacman")
        self.assertEqual(code, 0)
        self.assertIn(["sudo", "pacman", "-Rns", "--noconfirm", "libvirt"], host.calls)

    def test_unknown_package_manager_is_refused_not_treated_as_apt(self):
        host = teardown_host.Host(FakeHost(), lambda tool: f"/usr/bin/{tool}", "alice")
        with self.assertRaisesRegex(teardown_host.TeardownError, "zypper"):
            teardown_host.remove_packages(host, "zypper", assume_yes=True)

    def test_uninstall_turns_off_network_autostart_that_setup_turned_on(self):
        self.write_autostart_marker("default")
        host = FakeHost(installed=("libvirt",))
        code, out, _ = self.run_cli(host, "--uninstall", answer="uninstall", pkg_manager="pacman")
        self.assertEqual(code, 0, out)
        self.assertIn("Turn off autostart for libvirt network 'default' (setup turned it on)", out)
        disable = ["sudo", "virsh", "-c", "qemu:///system", "net-autostart", "--disable", "default"]
        self.assertIn(disable, host.calls)
        # Read before storage (and the marker in it) is deleted; run before packages go.
        self.assertLess(host.calls.index(disable),
                        host.calls.index(["sudo", "pacman", "-Rns", "libvirt"]))

    def test_uninstall_without_marker_leaves_network_autostart_alone(self):
        host = FakeHost()
        code, out, _ = self.run_cli(host, "--uninstall", answer="uninstall")
        self.assertEqual(code, 0, out)
        self.assertNotIn("autostart", out)
        self.assertFalse([c for c in host.calls if "net-autostart" in c])

    def test_clean_never_touches_network_autostart(self):
        self.write_autostart_marker("default")
        host = FakeHost()
        code, out, _ = self.run_cli(host)
        self.assertEqual(code, 0, out)
        self.assertNotIn("autostart", out)
        self.assertFalse([c for c in host.calls if "net-autostart" in c])

    def test_uninstall_skips_autostart_for_a_network_that_no_longer_exists(self):
        self.write_autostart_marker("default")
        host = FakeHost(networks=())
        code, out, _ = self.run_cli(host, "--uninstall", answer="uninstall")
        self.assertEqual(code, 0, out)
        self.assertFalse([c for c in host.calls if "net-autostart" in c])

    def test_corrupt_autostart_marker_does_not_block_clean(self):
        self.write_autostart_marker("--bad name")
        code, out, _ = self.run_cli(FakeHost())
        self.assertEqual(code, 0, out)

    def test_corrupt_autostart_marker_is_refused(self):
        self.write_autostart_marker("--bad name")
        host = FakeHost()
        code, _, err = self.run_cli(host, "--uninstall", answer="uninstall")
        self.assertEqual(code, 1)
        self.assertIn("autostart", err)
        self.assertEqual(host.calls, [])


class ImageTagTests(unittest.TestCase):
    def test_teardown_knows_every_tag_the_host_build_creates(self):
        calls = []
        orchestrator.build_image_archive(
            Path("/repo"), Path("/tmp/images.tar"), "podman",
            runner=lambda cmd, check: calls.append(cmd),
        )
        built = {cmd[i + 1] for cmd in calls if "build" in cmd
                 for i, arg in enumerate(cmd) if arg == "-t"}
        self.assertEqual(built, set(orchestrator.HOST_IMAGE_TAGS))


if __name__ == "__main__":
    unittest.main()
