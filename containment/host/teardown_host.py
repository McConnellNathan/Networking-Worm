#!/usr/bin/env python3
"""Undo the host setup: `make clean` and `make uninstall`.

clean      Removes what setup, provisioning and experiments created for this
           project: the libvirt domain, the VM storage directory (overlay, gold
           snapshot, markers, logs), the customized base image and its checksum
           receipt, and the experiment images in this user's rootless Podman.
           The next `make experiment` rebuilds everything from scratch.
uninstall  Runs clean, then reverts the system changes setup made: disables
           libvirt's units, removes this user from the libvirt and kvm groups,
           removes the Debian/Ubuntu kernel hook, turns off autostart for the
           provisioning network if setup turned it on (a marker in the storage
           directory records that), and removes the virtualization packages
           (dnf, apt-get or pacman). podman and curl stay installed: other tools
           (such as a devcontainer) commonly depend on them.

./experiments (the results library) is never touched. Every step checks what
exists first, so a rerun finishes a teardown that failed part-way.

Usage:
  python3 containment/host/teardown_host.py [--uninstall] [--yes] [--force]
  make clean | make uninstall          (YES=1 skips the prompt, FORCE=1 the
                                        unsynced-results check)
"""

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

if __package__:
    from . import orchestrator, preflight, setup_host
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from containment.host import orchestrator, preflight, setup_host
from containment.run_experiment import UNSYNCED_MARKER, default_experiments_dir  # noqa: E402

LIBVIRT_URI = setup_host.LIBVIRT_URI
HOST_GROUPS = ("libvirt", "kvm")
# Installed by setup but left by uninstall: commonly needed by other tools.
KEPT_PACKAGES = ("curl", "podman")
# libvirt network names as setup records them in the autostart marker.
NETWORK_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
# rm -rf of storage_dir must never reach a shared or system directory.
MIN_STORAGE_DEPTH = 4  # e.g. /var/lib/libvirt/x


class TeardownError(RuntimeError):
    pass


class Host:
    """The commands teardown runs, behind an injectable runner."""

    def __init__(self, runner, which, user):
        self.runner, self.which, self.user = runner, which, user

    def run(self, cmd):
        print("  $ " + " ".join(cmd), flush=True)
        self.runner(cmd, check=True)

    def query(self, cmd):
        """Read-only command; returns (exit status, stdout)."""
        result = self.runner(cmd, check=False, capture_output=True, text=True)
        return result.returncode, result.stdout or ""


def load_targets(config_path, *, uninstall=False):
    """Read and sanity-check the paths teardown deletes, before deleting any.

    For an uninstall, also read the network autostart marker (see
    read_autostart_marker); `clean` never touches the network.
    """
    cfg = preflight.load_vm_config(config_path)["vm"]
    name = cfg.get("name", "")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name):
        raise TeardownError("vm.name must be a simple filename-safe identifier.")
    paths = {}
    for key in ("base_image_path", "storage_dir"):
        value = cfg.get(key)
        if not value or not Path(value).is_absolute() or any(c in str(value) for c in "\n\r\0"):
            raise TeardownError(f"vm.{key} must be an absolute path.")
        paths[key] = Path(os.path.normpath(value))
    storage, base = paths["storage_dir"], paths["base_image_path"]
    if len(storage.parts) < MIN_STORAGE_DEPTH:
        raise TeardownError(f"Refusing to delete vm.storage_dir '{storage}': too close to the filesystem root.")
    if storage == base.parent or storage in base.parent.parents:
        raise TeardownError(
            f"Refusing to delete vm.storage_dir '{storage}': it contains the base image directory, "
            "which other VMs may share."
        )
    return {"name": name, "storage": storage, "base": base, "receipt": Path(f"{base}.sha256"),
            "autostarted_network": read_autostart_marker(storage) if uninstall else None}


def read_autostart_marker(storage):
    """The network whose autostart setup turned on, or None.

    Read before any step runs: removing storage_dir deletes the marker.
    """
    marker = storage / setup_host.AUTOSTART_MARKER
    if not marker.is_file():
        return None
    network = marker.read_text(encoding="utf-8").strip()
    if not NETWORK_NAME.fullmatch(network):
        raise TeardownError(f"Unreadable network autostart marker {marker}; inspect or delete it.")
    return network


def disable_network_autostart(host, network):
    """Turn off the autostart setup turned on, if the network still exists."""
    virsh = host.which("virsh")
    if not virsh:
        print(f"  virsh is not installed; no autostart to turn off for '{network}'.")
        return
    base = ["sudo", virsh, "-c", LIBVIRT_URI]
    if host.query([*base, "net-info", network])[0] != 0:
        print(f"  No libvirt network '{network}'.")
        return
    host.run([*base, "net-autostart", "--disable", network])


def remove_domain(host, name):
    virsh = host.which("virsh")
    if not virsh:
        print(f"  virsh is not installed; no domain '{name}' to remove.")
        return
    base = ["sudo", virsh, "-c", LIBVIRT_URI]
    code, out = host.query([*base, "list", "--all", "--name"])
    if code:
        raise TeardownError(f"Cannot list libvirt domains (virsh exited {code}).")
    if name not in out.split():
        print(f"  No libvirt domain '{name}'.")
        return
    _, state = host.query([*base, "domstate", name])
    if state.strip() != "shut off":
        host.run([*base, "destroy", name])
    host.run([*base, "undefine", name])


def remove_storage(host, storage):
    if not os.path.lexists(storage):
        print(f"  {storage} does not exist.")
        return
    host.run(["sudo", "rm", "-rf", "--", str(storage)])


def remove_base_image(host, base, receipt):
    present = [str(p) for p in (base, receipt) if os.path.lexists(p)]
    if not present:
        print(f"  {base} does not exist.")
        return
    host.run(["sudo", "rm", "-f", "--", *present])


def remove_podman_images(host):
    podman = host.which("podman")
    if not podman:
        print("  podman is not installed; no images to remove.")
        return
    present = [tag for tag in orchestrator.HOST_IMAGE_TAGS
               if host.query([podman, "image", "exists", tag])[0] == 0]
    if not present:
        print("  No experiment images in this user's Podman.")
        return
    host.run([podman, "rmi", *present])


def disable_units(host, pkg_manager):
    units = setup_host.LIBVIRT_UNITS[pkg_manager]
    _, out = host.query(["systemctl", "list-unit-files", "--no-legend", "--plain", *units])
    present = [u for u in units if u in {line.split()[0] for line in out.splitlines() if line.split()}]
    if not present:
        print("  No libvirt units installed.")
        return
    host.run(["sudo", "systemctl", "disable", "--now", *present])


def leave_groups(host):
    # The configured membership (id USER), not this process's possibly stale groups.
    _, out = host.query(["id", "-nG", host.user])
    member = set(out.split())
    groups = [g for g in HOST_GROUPS if g in member]
    if not groups:
        print(f"  {host.user} is not in {' or '.join(HOST_GROUPS)}.")
    for group in groups:
        host.run(["sudo", "gpasswd", "-d", host.user, group])


def remove_kernel_hook(host):
    hook_dir = Path(os.environ.get("HOST_KERNEL_POSTINST_DIR", "/etc/kernel/postinst.d"))
    hook = hook_dir / setup_host.KERNEL_HOOK_NAME
    if not os.path.lexists(hook):
        print(f"  {hook} does not exist.")
        return
    host.run(["sudo", "rm", "-f", "--", str(hook)])


def remove_packages(host, pkg_manager, assume_yes):
    if pkg_manager == "dnf":
        query, cmd, yes = ["rpm", "-q"], ["sudo", "dnf", "remove"], "-y"
    elif pkg_manager == "apt-get":
        query, cmd, yes = (["dpkg-query", "-W", "-f=${Status}"],
                           ["sudo", "apt-get", "remove", "--autoremove"], "-y")
    elif pkg_manager == "pacman":
        # -Rns also removes dependencies nothing else needs, and saved configs.
        query, cmd, yes = ["pacman", "-Q"], ["sudo", "pacman", "-Rns"], "--noconfirm"
    else:
        raise TeardownError(f"Unsupported package manager '{pkg_manager}'.")
    wanted = [p for p in setup_host.HOST_PACKAGES[pkg_manager] if p not in KEPT_PACKAGES]
    installed = [p for p in wanted if host.query([*query, p])[0] == 0]
    if not installed:
        print("  None of the virtualization packages are installed.")
        return
    # Without the yes flag the package manager shows what else it would remove and asks.
    host.run([*cmd, *([yes] if assume_yes else []), *installed])


def build_steps(targets, *, uninstall, pkg_manager, assume_yes):
    """Ordered (description, action) pairs; each action takes the Host."""
    t = targets
    steps = [
        (f"Stop and undefine the libvirt domain '{t['name']}'", lambda h: remove_domain(h, t["name"])),
        (f"Delete {t['storage']} (VM disk, gold snapshot, markers, logs)",
         lambda h: remove_storage(h, t["storage"])),
        (f"Delete the base image {t['base']} and its checksum receipt",
         lambda h: remove_base_image(h, t["base"], t["receipt"])),
        (f"Remove the Podman images {', '.join(orchestrator.HOST_IMAGE_TAGS)}", remove_podman_images),
    ]
    if uninstall:
        kept = ", ".join(KEPT_PACKAGES)
        steps += [
            (f"Disable {', '.join(setup_host.LIBVIRT_UNITS[pkg_manager])}",
             lambda h: disable_units(h, pkg_manager)),
            (f"Remove this user from the {' and '.join(HOST_GROUPS)} groups", leave_groups),
        ]
        if pkg_manager == "apt-get":
            steps.append((f"Delete the kernel hook {setup_host.KERNEL_HOOK_NAME}", remove_kernel_hook))
        network = t["autostarted_network"]
        if network:
            steps.append((f"Turn off autostart for libvirt network '{network}' (setup turned it on)",
                          lambda h: disable_network_autostart(h, network)))
        steps.append((f"Remove the virtualization packages (keeps {kept}); this affects every VM on this host",
                      lambda h: remove_packages(h, pkg_manager, assume_yes)))
    return steps


def confirm(uninstall, assume_yes, prompt, isatty):
    if assume_yes:
        return True
    if not isatty():
        print("No terminal to confirm on; rerun with YES=1 (or --yes).", file=sys.stderr)
        return False
    if uninstall:
        return prompt("Type 'uninstall' to proceed: ").strip() == "uninstall"
    return prompt("Proceed? [y/N] ").strip().lower() in ("y", "yes")


def main(argv=None, *, runner=subprocess.run, which=shutil.which, prompt=input,
         isatty=sys.stdin.isatty, pkg_manager=setup_host.parse_os_release, user=None):
    parser = argparse.ArgumentParser(description="Remove this project's setup from the host.")
    parser.add_argument("--uninstall", action="store_true",
                        help="Also remove packages, libvirt units, group membership and the kernel hook")
    parser.add_argument("--yes", action="store_true", help="Do not ask for confirmation")
    parser.add_argument("--force", action="store_true",
                        help="Delete the VM disk even when it holds results not yet copied out")
    parser.add_argument("--config", type=Path, default=preflight.DEFAULT_CONFIG_PATH)
    parser.add_argument("--experiments-dir", type=Path, default=default_experiments_dir())
    args = parser.parse_args(argv)

    if os.geteuid() == 0:
        print("Run as your normal user, not root; it uses sudo where needed "
              "and removes this user's Podman images.", file=sys.stderr)
        return 1
    try:
        targets = load_targets(args.config, uninstall=args.uninstall)
    except (TeardownError, preflight.PreflightError) as exc:
        print(f"Teardown refused: {exc}", file=sys.stderr)
        return 1
    if (args.experiments_dir / UNSYNCED_MARKER).is_file() and not args.force:
        print(
            "The last experiment's results are still on the VM disk, and teardown deletes it.\n"
            "  Copy them out first:   python3 containment/run_experiment.py --sync-only\n"
            "  Or discard them:       make clean FORCE=1",
            file=sys.stderr,
        )
        return 1

    manager = pkg_manager() if args.uninstall else "dnf"
    steps = build_steps(targets, uninstall=args.uninstall, pkg_manager=manager, assume_yes=args.yes)
    print("This removes from the host:" if args.uninstall else "This removes the project setup:")
    for description, _ in steps:
        print(f"  - {description}")
    print(f"  ({args.experiments_dir} is kept.)")
    if not confirm(args.uninstall, args.yes, prompt, isatty):
        print("Nothing removed.")
        return 1

    host = Host(runner, which, user or setup_host.invoking_user())
    failed = []
    for description, action in steps:
        print(f"\n{description}...", flush=True)
        try:
            action(host)
        except (TeardownError, subprocess.CalledProcessError, OSError) as exc:
            print(f"  FAILED: {exc}", file=sys.stderr)
            failed.append(description)

    if failed:
        print("\nTeardown incomplete. These steps failed (rerun to retry):", file=sys.stderr)
        for description in failed:
            print(f"  - {description}", file=sys.stderr)
        return 1
    if args.uninstall:
        print("\n[UNINSTALLED] Log out and back in to drop the libvirt/kvm groups from your session.")
    else:
        print("\n[CLEAN] The next 'make experiment' sets up and provisions from scratch.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
