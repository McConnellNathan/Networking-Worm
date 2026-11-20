"""Run a copied setup script against inert command doubles, never real sudo.

Every privileged/network/image command is replaced on PATH. The doubles refuse
filesystem writes outside the temporary fixture. Only a synthetic password and
synthetic image bytes are used; no host setup or VM operation is performed.
"""

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

# This executable implements only the commands used by the setup script.
FAKE_COMMAND = r"""#!/usr/bin/env python3
import hashlib, json, os, pathlib, shutil, stat, sys, tempfile
root = pathlib.Path(os.environ["FIXTURE_ROOT"])
log = pathlib.Path(os.environ["COMMAND_LOG"])
args = sys.argv[1:]
name = pathlib.Path(sys.argv[0]).name
via_sudo = name == "sudo"
if name == "sudo":
    name, args = args[0], args[1:]
with log.open("a") as stream:
    stream.write(json.dumps({"command": name, "args": args, "via_sudo": via_sudo}) + "\n")
def safe(value):
    path = pathlib.Path(value)
    if not path.is_absolute():
        path = pathlib.Path.cwd() / path
    if not path.resolve().is_relative_to(root.resolve()):
        raise SystemExit("refusing nonfixture path")
    return path
if name in ("apt-get", "dnf", "usermod", "systemctl", "chown", "restorecon"):
    pass
elif name == "pacman":
    if os.environ.get("PACMAN_FAIL"):
        raise SystemExit(1)
elif name == "virsh":
    # Stateful libvirt networks: {"name": {"active": bool, "autostart": bool}}.
    state_file = pathlib.Path(os.environ["NET_STATE"])
    nets = json.loads(state_file.read_text())
    action, net = args[2], args[-1]
    if net not in nets:
        print(f"error: failed to get network '{net}'", file=sys.stderr)
        raise SystemExit(1)
    if action == "net-info":
        yes = lambda flag: "yes" if flag else "no"
        print(f"Name:           {net}\nUUID:           0\nActive:         {yes(nets[net]['active'])}\n"
              f"Persistent:     yes\nAutostart:      {yes(nets[net]['autostart'])}\nBridge:         virbr0")
    elif action == "net-start":
        nets[net]["active"] = True
    elif action == "net-autostart":
        nets[net]["autostart"] = "--disable" not in args
    else:
        raise SystemExit("unexpected virsh action: " + action)
    state_file.write_text(json.dumps(nets))
elif name == "chmod":
    safe(args[-1]).chmod(int(args[-2], 8))
elif name == "mkdir":
    for item in args:
        if not item.startswith("-"):
            safe(item).mkdir(parents=True, exist_ok=True)
elif name in ("curl", "wget"):
    option = "--output" if "--output" in args else "-O"
    target = safe(args[args.index(option) + 1])
    target.write_bytes(b"fixture downloaded image")
    if os.environ.get("DOWNLOAD_FAIL"):
        raise SystemExit(1)
elif name == "virt-customize":
    if os.environ.get("CUSTOMIZE_FAIL"):
        raise SystemExit(1)
    with log.open("a") as stream:
        stream.write(json.dumps({"supermin_kernel": os.environ.get("SUPERMIN_KERNEL")}) + "\n")
    password_arg = args[args.index("--root-password") + 1]
    if password_arg.startswith("file:"):
        password_file = safe(password_arg[5:])
        with log.open("a") as stream:
            stream.write(json.dumps({"secret_path": str(password_file),
                "secret_mode": stat.S_IMODE(password_file.stat().st_mode),
                "secret_matches": password_file.read_text().strip() == "fixture-password-123"}) + "\n")
    target = safe(args[args.index("-a") + 1])
    target.write_bytes(target.read_bytes() + b" customized")
elif name == "install":
    source, destination = map(safe, args[-2:])
    shutil.copyfile(source, destination)
    os.chmod(destination, int(args[args.index("-m") + 1], 8) if "-m" in args else 0o755)
elif name == "mktemp":
    template = safe(args[-1])
    fd, path = tempfile.mkstemp(prefix=".published-", dir=template.parent)
    os.close(fd)
    print(path)
elif name == "ln":
    source, destination = map(safe, args[-2:])
    os.link(source, destination)
elif name == "rm":
    for value in args:
        if not value.startswith("-"):
            safe(value).unlink(missing_ok=True)
else:
    raise SystemExit("unexpected command: " + name)
"""


class SetupHostTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root.chmod(0o711)
        host = self.root / "containment" / "host"
        config_dir = host.parent / "config"
        host.mkdir(parents=True)
        config_dir.mkdir()
        source = Path(__file__).resolve().parents[1] / "containment" / "host"
        self.script = host / "setup_host.py"
        shutil.copyfile(source / "setup_host.py", self.script)
        shutil.copyfile(source / "preflight.py", host / "preflight.py")
        guest_source = Path(__file__).resolve().parents[1] / "containment" / "guest"
        if guest_source.exists():
            shutil.copytree(guest_source, host.parent / "guest")
        self.base = self.root / "images" / "base.qcow2"
        self.base.parent.mkdir(mode=0o711)
        self.storage = self.root / "images" / "guests"
        config = {
            "name": "fixture",
            "memory_mb": 2048,
            "vcpus": 2,
            "disk_size_gb": 30,
            "base_image_path": str(self.base),
            "storage_dir": str(self.storage),
        }
        self.config = config_dir / "vm.toml"
        self.config.write_text(
            "[vm]\n" + "\n".join(f"{k} = {json.dumps(v)}" for k, v in config.items())
        )
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for name in (
            "sudo",
            "curl",
            "wget",
            "virt-customize",
            "apt-get",
            "dnf",
            "pacman",
            "usermod",
            "systemctl",
            "qemu-system-x86_64",
            "qemu-img",
            "virsh",
            "virt-copy-out",
            "podman",
        ):
            executable = self.bin / name
            executable.write_text(FAKE_COMMAND)
            executable.chmod(0o755)
        for name in ("bash", "python3", "dirname", "mktemp", "rm"):
            (self.bin / name).symlink_to(shutil.which(name))
        self.log = self.root / "commands.jsonl"
        self.scratch = self.root / "tmp"
        self.scratch.mkdir()
        self.env = dict(
            os.environ,
            PATH=str(self.bin),
            FIXTURE_ROOT=str(self.root),
            COMMAND_LOG=str(self.log),
            TMPDIR=str(self.scratch),
            USER="fixture-user",
            PYTHONDONTWRITEBYTECODE="1",
        )
        self.sha256 = hashlib.sha256(b"fixture downloaded image").hexdigest()
        self.os_release = self.root / "os-release"
        self.os_release.write_text("ID=ubuntu\n")
        self.env["HOST_OS_RELEASE"] = str(self.os_release)
        # A fixture /boot whose kernel the user can read, so tests never
        # depend on the real host's /boot permissions.
        self.boot = self.root / "boot"
        self.boot.mkdir()
        self.kernel = self.boot / "vmlinuz-fixture"
        self.kernel.write_bytes(b"fixture kernel")
        self.env["HOST_BOOT_DIR"] = str(self.boot)
        self.hook = self.root / "postinst.d" / "zz-networking-worm-guestfs-kernel"
        self.env["HOST_KERNEL_POSTINST_DIR"] = str(self.hook.parent)
        # An empty fixture /usr/lib/modules, so the real host's never counts.
        self.modules = self.root / "modules"
        self.modules.mkdir()
        self.env["HOST_MODULES_DIR"] = str(self.modules)
        # libvirt's NAT network as Fedora and Ubuntu ship it: active and autostarted.
        self.net_state = self.root / "networks.json"
        self.set_networks(default=(True, True))
        self.env["NET_STATE"] = str(self.net_state)
        self.marker = self.storage / ".setup-autostarted-network"

    def set_networks(self, **nets):
        self.net_state.write_text(json.dumps(
            {name: {"active": active, "autostart": autostart} for name, (active, autostart) in nets.items()}
        ))

    def networks(self):
        return json.loads(self.net_state.read_text())

    def virsh_actions(self):
        return [e["args"][2:] for e in self.events() if e.get("command") == "virsh"]

    def run_setup(self, *, sha256=None, extra_env=None, tracing=False):
        env = self.env | (extra_env or {})
        command = [
            sys.executable,
            str(self.script),
            "--image-url",
            "https://example.invalid/fixture.qcow2",
            "--sha256",
            sha256 or self.sha256,
        ]
        return subprocess.run(
            command,
            check=False,
            input="fixture-password-123\n",
            text=True,
            capture_output=True,
            env=env,
            cwd=self.root,
            timeout=15,
        )

    def events(self):
        return (
            [json.loads(line) for line in self.log.read_text().splitlines()]
            if self.log.exists()
            else []
        )

    def assert_storage_search_only(self):
        mode = stat.S_IMODE(self.storage.stat().st_mode)
        self.assertEqual(mode, 0o2771)
        chmod_events = [e for e in self.events() if e.get("command") == "chmod"]
        self.assertTrue(chmod_events)
        for event in chmod_events:
            self.assertEqual(int(event["args"][-2], 8) & 0o007, 0o001)

    def test_ubuntu_storage_allows_search_without_world_listing_or_write(self):
        result = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_storage_search_only()

    def test_fedora_uses_the_same_storage_permission_policy(self):
        self.os_release.write_text("ID=fedora\n")
        result = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_storage_search_only()

    def test_inaccessible_storage_parent_fails_clearly(self):
        self.base.parent.chmod(0o700)
        result = self.run_setup()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Parent directory lacks search permission", result.stderr)
        self.assertFalse(self.base.exists())

    def test_restorecon_labels_fedora_storage_when_available(self):
        restorecon = self.bin / "restorecon"
        restorecon.write_text(FAKE_COMMAND)
        restorecon.chmod(0o755)
        self.os_release.write_text("ID=fedora\n")
        result = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            {"command": "restorecon", "args": [str(self.storage)], "via_sudo": True},
            self.events(),
        )
        self.assertIn(
            {"command": "restorecon", "args": [str(self.base), str(self.base) + ".sha256"], "via_sudo": True},
            self.events(),
        )

    def test_missing_restorecon_does_not_block_ubuntu(self):
        result = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(e.get("command") == "restorecon" for e in self.events()))

    def test_verified_existing_image_repairs_storage_without_overwrite(self):
        self.storage.mkdir(mode=0o2770)
        self.storage.chmod(0o2770)
        self.base.write_bytes(b"already customized")
        Path(str(self.base) + ".sha256").write_text(hashlib.sha256(self.base.read_bytes()).hexdigest())
        result = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_storage_search_only()
        self.assertEqual(self.base.read_bytes(), b"already customized")
        self.assertFalse(any(e.get("command") in ("curl", "virt-customize") for e in self.events()))

    def test_ubuntu_uses_apt_and_libvirtd(self):
        result = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stderr)
        events = self.events()
        self.assertIn({"command": "apt-get", "args": ["update"], "via_sudo": True}, events)
        self.assertIn(
            {
                "command": "apt-get",
                "via_sudo": True,
                "args": [
                    "install",
                    "-y",
                    "qemu-system-x86",
                    "qemu-utils",
                    "libvirt-daemon-system",
                    "libvirt-clients",
                    "python3-libvirt",
                    "guestfs-tools",
                    "curl",
                    "podman",
                    "python3-matplotlib",
                ],
            },
            events,
        )
        self.assertIn(
            {"command": "systemctl", "args": ["enable", "--now", "libvirtd"], "via_sudo": True}, events
        )
        self.assertFalse(any(e.get("command") == "dnf" for e in events))

    def test_fedora_uses_dnf_and_modular_libvirt_sockets(self):
        self.os_release.write_text("ID=fedora\n")
        result = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stderr)
        events = self.events()
        self.assertIn(
            {
                "command": "dnf",
                "via_sudo": True,
                "args": [
                    "install",
                    "-y",
                    "qemu-kvm",
                    "qemu-img",
                    "libvirt-daemon-kvm",
                    "libvirt-client",
                    "python3-libvirt",
                    "guestfs-tools",
                    "curl",
                    "podman",
                    "python3-matplotlib",
                ],
            },
            events,
        )
        self.assertIn(
            {
                "command": "systemctl",
                "via_sudo": True,
                "args": [
                    "enable",
                    "--now",
                    "virtqemud.socket",
                    "virtlogd.socket",
                    "virtlockd.socket",
                ],
            },
            events,
        )
        self.assertFalse(any(e.get("command") == "apt-get" for e in events))
        self.assertTrue(self.base.exists())

    def test_debian_family_uses_apt(self):
        self.os_release.write_text('ID=derivative\nID_LIKE="debian"\n')
        result = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn({"command": "apt-get", "args": ["update"], "via_sudo": True}, self.events())

    def test_fedora_customization_runs_as_invoking_user(self):
        self.os_release.write_text("ID=fedora\n")
        result = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stderr)
        customize = next(e for e in self.events() if e.get("command") == "virt-customize")
        self.assertFalse(customize["via_sudo"])

    def test_ubuntu_makes_root_only_kernel_readable_and_installs_hook(self):
        # Ubuntu ships /boot/vmlinuz-* root-only; libguestfs runs as the user.
        self.kernel.chmod(0o000)
        result = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            {"command": "chmod", "args": ["0644", str(self.kernel)], "via_sudo": True},
            self.events(),
        )
        self.assertEqual(stat.S_IMODE(self.kernel.stat().st_mode), 0o644)
        # The hook keeps future kernels readable after upgrades.
        self.assertEqual(stat.S_IMODE(self.hook.stat().st_mode), 0o755)
        self.assertIn('chmod 0644 "${2:-/boot/vmlinuz-$1}"', self.hook.read_text())
        customize = next(e for e in self.events() if e.get("command") == "virt-customize")
        self.assertFalse(customize["via_sudo"])

    def test_ubuntu_with_readable_kernel_still_installs_hook(self):
        result = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.hook.is_file())
        self.assertFalse(any(
            e.get("command") == "chmod" and e["args"][-1] == str(self.kernel) for e in self.events()
        ))

    def test_fedora_never_touches_boot_or_kernel_hooks(self):
        self.os_release.write_text("ID=fedora\n")
        result = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.hook.exists())

    def test_fedora_unreadable_kernel_fails_before_download(self):
        self.os_release.write_text("ID=fedora\n")
        self.kernel.chmod(0o000)
        result = self.run_setup()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not readable", result.stderr)
        self.assertFalse(any(e.get("command") == "curl" for e in self.events()))

    def test_readable_host_kernel_customizes_as_invoking_user(self):
        result = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stderr)
        customize = next(e for e in self.events() if e.get("command") == "virt-customize")
        self.assertFalse(customize["via_sudo"])

    def test_missing_tool_after_install_fails_before_download(self):
        (self.bin / "virt-customize").unlink()
        result = self.run_setup()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("did not provide virt-customize", result.stderr)
        self.assertFalse(any(e.get("command") == "curl" for e in self.events()))

    def test_packages_and_groups_installed_even_when_verified_image_exists(self):
        # A host that already has the image (e.g. copied in) still needs the
        # virtualization packages and group membership.
        self.base.write_bytes(b"already customized")
        Path(str(self.base) + ".sha256").write_text(hashlib.sha256(self.base.read_bytes()).hexdigest())
        result = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = [e.get("command") for e in self.events()]
        self.assertIn("apt-get", commands)
        self.assertIn(
            {"command": "usermod", "args": ["-aG", "libvirt,kvm", "fixture-user"], "via_sudo": True},
            self.events(),
        )

    def test_missing_package_manager_fails_before_download(self):
        self.os_release.write_text("ID=fedora\n")
        (self.bin / "dnf").unlink()
        result = self.run_setup()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            "Required host package manager 'dnf' is unavailable", result.stderr
        )
        self.assertFalse(any(e.get("command") == "curl" for e in self.events()))

    def test_unsupported_distribution_fails_before_download_or_install(self):
        self.os_release.write_text("ID=gentoo\n")
        result = self.run_setup()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unsupported host distribution", result.stderr)
        self.assertFalse(
            any(e.get("command") in ("curl", "apt-get", "dnf") for e in self.events())
        )

    # CachyOS / Arch (pacman)

    PACMAN_PACKAGES = [
        "qemu-system-x86", "qemu-img", "libvirt", "libvirt-python", "guestfs-tools",
        "curl", "podman", "python-matplotlib", "dnsmasq",
    ]

    def test_cachyos_installs_with_pacman_without_upgrading(self):
        self.os_release.write_text('ID=cachyos\nID_LIKE=arch\n')
        result = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stderr)
        pacman = [e for e in self.events() if e.get("command") == "pacman"]
        self.assertEqual(pacman, [{
            "command": "pacman", "via_sudo": True,
            "args": ["-S", "--needed", "--noconfirm", *self.PACMAN_PACKAGES],
        }])
        # Never a partial upgrade (-Sy) or a full one (-Syu).
        for flag in ("-y", "-Sy", "-Syu"):
            self.assertNotIn(flag, pacman[0]["args"])
        self.assertFalse(any(e.get("command") in ("apt-get", "dnf") for e in self.events()))

    def test_arch_uses_pacman(self):
        self.os_release.write_text("ID=arch\n")
        result = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(any(e.get("command") == "pacman" for e in self.events()))

    def test_arch_derivative_is_not_matched_on_id_like(self):
        self.os_release.write_text('ID=endeavouros\nID_LIKE=arch\n')
        result = self.run_setup()
        self.assertEqual(result.returncode, 1)
        self.assertIn("Unsupported host distribution: endeavouros", result.stderr)
        self.assertFalse(any(e.get("command") in ("pacman", "curl") for e in self.events()))

    def test_pacman_enables_modular_sockets_including_the_network_daemon(self):
        self.os_release.write_text("ID=cachyos\n")
        result = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn({
            "command": "systemctl", "via_sudo": True,
            "args": ["enable", "--now", "virtqemud.socket", "virtnetworkd.socket",
                     "virtlogd.socket", "virtlockd.socket"],
        }, self.events())

    def test_pacman_failure_suggests_a_full_upgrade_and_stops(self):
        self.os_release.write_text("ID=cachyos\n")
        result = self.run_setup(extra_env={"PACMAN_FAIL": "1"})
        self.assertEqual(result.returncode, 1)
        self.assertIn("sudo pacman -Syu", result.stderr)
        self.assertIn("make setup", result.stderr)
        self.assertFalse(any(e.get("command") in ("systemctl", "curl") for e in self.events()))

    @unittest.skipIf(os.geteuid() == 0, "root can read any file")
    def test_cachyos_root_only_efi_boot_uses_the_modules_kernel(self):
        self.os_release.write_text("ID=cachyos\n")
        self.kernel.chmod(0o000)  # FAT /boot mounted fmask=0077
        modules_kernel = self.modules / os.uname().release / "vmlinuz"
        modules_kernel.parent.mkdir()
        modules_kernel.write_bytes(b"fixture kernel")
        result = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stderr)
        # The EFI partition is never chmodded; supermin is pointed at the modules copy.
        self.assertFalse(any(
            e.get("command") == "chmod" and e["args"][-1] == str(self.kernel) for e in self.events()
        ))
        self.assertIn({"supermin_kernel": str(modules_kernel)}, self.events())

    @unittest.skipIf(os.geteuid() == 0, "root can read any file")
    def test_unreadable_kernel_error_names_the_modules_fallback(self):
        self.os_release.write_text("ID=cachyos\n")
        self.kernel.chmod(0o000)
        result = self.run_setup()
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"{self.modules}/{os.uname().release}/vmlinuz", result.stderr)

    def test_readable_boot_kernel_sets_no_supermin_override(self):
        result = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn({"supermin_kernel": None}, self.events())

    # Provisioning network (every distro)

    def test_active_autostarted_network_is_left_alone(self):
        result = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.virsh_actions(), [["net-info", "default"]])
        self.assertFalse(self.marker.exists())

    def test_inactive_network_is_started_and_autostarted_with_a_marker(self):
        self.os_release.write_text("ID=cachyos\n")
        self.set_networks(default=(False, False))
        result = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.virsh_actions(), [
            ["net-info", "default"], ["net-start", "default"], ["net-autostart", "default"],
        ])
        self.assertTrue(all(e["via_sudo"] for e in self.events() if e.get("command") == "virsh"))
        self.assertEqual(self.networks(), {"default": {"active": True, "autostart": True}})
        self.assertEqual(self.marker.read_text().strip(), "default")

    def test_active_network_without_autostart_only_gets_autostart(self):
        self.set_networks(default=(True, False))
        result = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.virsh_actions(), [["net-info", "default"], ["net-autostart", "default"]])
        self.assertEqual(self.marker.read_text().strip(), "default")

    def test_undefined_network_fails_with_its_name_and_is_never_defined(self):
        self.set_networks(other=(True, True))
        result = self.run_setup()
        self.assertEqual(result.returncode, 1)
        self.assertIn("'default'", result.stderr)
        self.assertIn("docs/host-setup.md", result.stderr)
        self.assertEqual(self.virsh_actions(), [["net-info", "default"]])
        self.assertFalse(self.base.exists())

    def test_configured_provisioning_network_name_is_used(self):
        with self.config.open("a") as stream:
            stream.write('\nprovisioning_network = "lab-nat"\n')
        self.set_networks(**{"lab-nat": (False, True)})
        result = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.virsh_actions(), [["net-info", "lab-nat"], ["net-start", "lab-nat"]])
        self.assertFalse(self.marker.exists())

    def test_network_is_ensured_when_the_verified_image_already_exists(self):
        self.base.write_bytes(b"already customized")
        Path(str(self.base) + ".sha256").write_text(hashlib.sha256(self.base.read_bytes()).hexdigest())
        self.set_networks(default=(False, False))
        result = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.networks(), {"default": {"active": True, "autostart": True}})
        self.assertTrue(self.marker.is_file())

    def test_checksum_mismatch_prevents_customization_and_publication(self):
        result = self.run_setup(sha256="0" * 64)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.base.exists())
        self.assertFalse(
            any(e.get("command") == "virt-customize" for e in self.events())
        )

    def test_password_never_appears_in_arguments_or_trace(self):
        result = self.run_setup(tracing=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(
            "fixture-password-123", result.stdout + result.stderr + self.log.read_text()
        )
        secrets = [e for e in self.events() if "secret_path" in e]
        self.assertEqual(len(secrets), 1)
        self.assertEqual(secrets[0]["secret_mode"], 0o600)
        self.assertTrue(secrets[0]["secret_matches"])
        self.assertFalse(Path(secrets[0]["secret_path"]).exists())
        command = next(e for e in self.events() if e.get("command") == "virt-customize")
        self.assertIn("--no-network", command["args"])

    def test_success_records_customized_digest(self):
        result = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stderr)
        expected = hashlib.sha256(b"fixture downloaded image customized").hexdigest()
        self.assertEqual(Path(str(self.base) + ".sha256").read_text().strip(), expected)

    def test_customization_installs_guest_containment_controls(self):
        result = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stderr)
        command = next(e for e in self.events() if e.get("command") == "virt-customize")
        args = command["args"]
        self.assertIn("/etc/containment/mode:experiment", " ".join(args))
        self.assertIn("containment-guest-control", " ".join(args))
        self.assertIn("containment-experiment.service", " ".join(args))
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_customization_copies_containers_directory_when_present(self):
        containers_dir = (self.root / "containers").resolve()
        containers_dir.mkdir()
        (containers_dir / "node").mkdir()
        (containers_dir / "node" / "Containerfile").write_text("FROM alpine:3.20.3\n")
        result = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stderr)
        command = next(e for e in self.events() if e.get("command") == "virt-customize")
        args_str = " ".join(command["args"])
        self.assertIn(f"--copy-in {containers_dir}:/root/", args_str)

    def test_download_failure_leaves_no_public_image(self):
        result = self.run_setup(extra_env={"DOWNLOAD_FAIL": "1"})
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.base.exists())
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_customization_failure_leaves_no_public_image(self):
        result = self.run_setup(extra_env={"CUSTOMIZE_FAIL": "1"})
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.base.exists())
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_legacy_image_without_receipt_is_rejected(self):
        self.base.parent.mkdir(exist_ok=True)
        self.base.write_bytes(b"unknown existing image")
        result = self.run_setup()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.base.read_bytes(), b"unknown existing image")

    def test_verified_existing_image_is_reused(self):
        self.base.parent.mkdir(exist_ok=True)
        self.base.write_bytes(b"already customized")
        Path(str(self.base) + ".sha256").write_text(
            hashlib.sha256(self.base.read_bytes()).hexdigest()
        )
        result = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.base.read_bytes(), b"already customized")
        self.assertFalse(
            any(
                e.get("command") in ("curl", "wget", "virt-customize")
                for e in self.events()
            )
        )


if __name__ == "__main__":
    unittest.main()
