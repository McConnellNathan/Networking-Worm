#!/usr/bin/env python3
"""Host setup script: installs virtualization packages, configures permissions, and customizes base image."""

import argparse
import getpass
import hashlib
import os
import pwd
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = SCRIPT_DIR.parent / "config" / "vm.toml"

# Packages per package manager. Ubuntu needs 24.04+ (guestfs-tools, Python 3.11).
# Podman builds the experiment container images on the host (ADR 0004).
# python3-matplotlib draws the per-experiment analysis output (python3 -m analysis).
HOST_PACKAGES = {
    "apt-get": (
        "qemu-system-x86", "qemu-utils", "libvirt-daemon-system", "libvirt-clients",
        "python3-libvirt", "guestfs-tools", "curl", "podman", "python3-matplotlib",
    ),
    "dnf": (
        "qemu-kvm", "qemu-img", "libvirt-daemon-kvm", "libvirt-client",
        "python3-libvirt", "guestfs-tools", "curl", "podman", "python3-matplotlib",
    ),
    # Arch/CachyOS (experimental). dnsmasq serves DHCP/DNS on libvirt's NAT
    # provisioning network; Arch's libvirt package does not pull it in.
    "pacman": (
        "qemu-system-x86", "qemu-img", "libvirt", "libvirt-python", "guestfs-tools",
        "curl", "podman", "python-matplotlib", "dnsmasq",
    ),
}
# libvirt units setup enables. Debian/Ubuntu still ship the monolithic libvirtd
# daemon; Fedora and Arch use libvirt's modular daemons, started on demand by
# sockets. Arch also needs virtnetworkd, which serves `virsh net-*`.
LIBVIRT_UNITS = {
    "apt-get": ("libvirtd",),
    "dnf": ("virtqemud.socket", "virtlogd.socket", "virtlockd.socket"),
    "pacman": ("virtqemud.socket", "virtnetworkd.socket", "virtlogd.socket", "virtlockd.socket"),
}
LIBVIRT_URI = "qemu:///system"
# Written into storage_dir when setup turns on the provisioning network's
# autostart, so `make uninstall` turns it off again only in that case.
AUTOSTART_MARKER = ".setup-autostarted-network"
PACMAN_STALE_HINT = (
    "pacman could not install the host packages; the package database may be stale. "
    "Run 'sudo pacman -Syu' first, then rerun 'make setup'."
)
# Host executables the setup and experiment need, whatever the distribution.
REQUIRED_TOOLS = (
    "qemu-system-x86_64", "qemu-img", "virsh", "virt-customize", "virt-copy-out", "curl",
    "podman",
)


def run_cmd(cmd, check=True, capture_output=False, text=True):
    return subprocess.run(cmd, check=check, capture_output=capture_output, text=text)


def check_storage_parents(paths):
    # libvirt's QEMU process needs traverse (+x) permissions on parent directories
    for configured in paths:
        for parent in (configured.parent, *configured.parent.parents):
            if not parent.is_dir() or not (parent.stat().st_mode & stat.S_IXOTH):
                print(f"Parent directory lacks search permission for libvirt QEMU: {parent}", file=sys.stderr)
                sys.exit(1)


def invoking_user():
    return os.environ.get("USER") or pwd.getpwuid(os.getuid()).pw_name


def configure_storage(storage_dir, base_image_path):
    run_cmd(["sudo", "mkdir", "-p", "--", str(storage_dir), str(base_image_path.parent)])
    check_storage_parents([storage_dir, base_image_path])
    user = invoking_user()
    run_cmd(["sudo", "chown", f"{user}:libvirt", str(storage_dir)])
    # mode 2771: setgid + traversal for others (needed by libvirt QEMU user)
    run_cmd(["sudo", "chmod", "2771", str(storage_dir)])
    if shutil.which("restorecon"):
        run_cmd(["sudo", "restorecon", str(storage_dir)])


def parse_os_release():
    release_file = Path(os.environ.get("HOST_OS_RELEASE", "/etc/os-release"))
    if not release_file.is_file():
        print(f"Cannot identify host distribution: missing {release_file}", file=sys.stderr)
        sys.exit(1)

    props = {}
    for line in release_file.read_text(encoding="utf-8").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            props[k.strip()] = v.strip().strip('"').strip("'")

    distro = props.get("ID", "").lower()
    like = props.get("ID_LIKE", "").lower()

    if distro in ("ubuntu", "debian") or "debian" in like or "ubuntu" in like:
        pkg_manager = "apt-get"
    elif distro == "fedora" or "fedora" in like:
        pkg_manager = "dnf"
    elif distro in ("cachyos", "arch"):
        # Matched on ID only: other Arch derivatives (ID_LIKE=arch) are untested.
        pkg_manager = "pacman"
    else:
        print(f"Unsupported host distribution: {distro or 'unknown'}", file=sys.stderr)
        sys.exit(1)

    if not shutil.which(pkg_manager):
        print(f"Required host package manager '{pkg_manager}' is unavailable.", file=sys.stderr)
        sys.exit(1)

    return pkg_manager


def install_host_packages(pkg_manager):
    """Install virtualization packages, start libvirt, and join its groups.

    Idempotent, so it runs on every setup, including when the image exists.
    """
    print("Installing host dependencies and configuring libvirt...")
    if pkg_manager == "apt-get":
        run_cmd(["sudo", "apt-get", "update"])
        run_cmd(["sudo", "apt-get", "install", "-y", *HOST_PACKAGES["apt-get"]])
    elif pkg_manager == "pacman":
        # -S --needed without -y: never a partial upgrade, and never a full one.
        try:
            run_cmd(["sudo", "pacman", "-S", "--needed", "--noconfirm", *HOST_PACKAGES["pacman"]])
        except subprocess.CalledProcessError:
            print(PACMAN_STALE_HINT, file=sys.stderr)
            sys.exit(1)
    else:
        run_cmd(["sudo", "dnf", "install", "-y", *HOST_PACKAGES["dnf"]])
    units = LIBVIRT_UNITS[pkg_manager]

    for tool in REQUIRED_TOOLS:
        if not shutil.which(tool):
            print(f"Host package installation did not provide {tool}.", file=sys.stderr)
            sys.exit(1)

    run_cmd(["sudo", "systemctl", "enable", "--now", *units])
    run_cmd(["sudo", "usermod", "-aG", "libvirt,kvm", invoking_user()])
    ensure_kernel_readable(pkg_manager)


# Kernel postinst hook (Debian/Ubuntu): keeps newly installed kernels readable.
# Hooks get the kernel version as $1 and the image path as $2.
KERNEL_HOOK_NAME = "zz-networking-worm-guestfs-kernel"
KERNEL_HOOK = """#!/bin/sh
# Installed by Networking-Worm host setup (containment/host/setup_host.py).
# libguestfs (virt-customize, virt-copy-out) runs as a normal user and boots the
# host kernel, but Debian/Ubuntu install kernels as root-only (0600).
set -e
chmod 0644 "${2:-/boot/vmlinuz-$1}"
"""


def kernel_dirs():
    """/boot and /usr/lib/modules, overridable so tests never read the host's."""
    return (
        Path(os.environ.get("HOST_BOOT_DIR", "/boot")),
        Path(os.environ.get("HOST_MODULES_DIR", "/usr/lib/modules")),
    )


def ensure_provisioning_network(network, storage_dir):
    """Make sure the provisioning VM's libvirt NAT network is active and autostarted.

    Fedora and Ubuntu ship libvirt's 'default' network already active and
    autostarted; Arch defines it but leaves it off. Idempotent. Never defines a
    network. When setup turns autostart on, it records that in storage_dir so
    `make uninstall` can turn it off again. Experiment VMs have no NIC at all.
    """
    virsh = ["sudo", "virsh", "-c", LIBVIRT_URI]
    info = run_cmd([*virsh, "net-info", network], check=False, capture_output=True)
    if info.returncode != 0:
        print(
            f"libvirt network '{network}' (vm.provisioning_network) is not defined, so the "
            "provisioning VM would have no network. Define it (libvirt ships 'default'), "
            "then rerun setup; see docs/host-setup.md.",
            file=sys.stderr,
        )
        sys.exit(1)
    fields = {}
    for line in info.stdout.splitlines():
        key, sep, value = line.partition(":")
        if sep:
            fields[key.strip()] = value.strip().lower()

    if fields.get("Active") != "yes":
        print(f"Starting libvirt network '{network}' for provisioning...")
        run_cmd([*virsh, "net-start", network])
    if fields.get("Autostart") != "yes":
        print(f"Turning on autostart for libvirt network '{network}'...")
        run_cmd([*virsh, "net-autostart", network])
        (Path(storage_dir) / AUTOSTART_MARKER).write_text(network + "\n", encoding="utf-8")


def ensure_kernel_readable(pkg_manager):
    """Let libguestfs, running as this user, read the host kernel.

    Debian/Ubuntu install /boot/vmlinuz-* as root-only, so there setup makes the
    current kernels readable and installs a hook for future ones. Other hosts
    ship readable kernels; Arch-based hosts with a root-only EFI /boot keep a
    readable copy in /usr/lib/modules, which is never chmodded. If neither is
    readable, fail before downloading anything.
    """
    from preflight import guestfs_kernel_readable

    boot_dir, modules_dir = kernel_dirs()
    if pkg_manager == "apt-get":
        for kernel in sorted(boot_dir.glob("vmlinuz-*")):
            if not os.access(kernel, os.R_OK):
                run_cmd(["sudo", "chmod", "0644", str(kernel)])
        hook_dir = Path(os.environ.get("HOST_KERNEL_POSTINST_DIR", "/etc/kernel/postinst.d"))
        hook = hook_dir / KERNEL_HOOK_NAME
        if not hook.is_file():
            with tempfile.TemporaryDirectory() as tmp:
                staged = Path(tmp) / KERNEL_HOOK_NAME
                staged.write_text(KERNEL_HOOK, encoding="utf-8")
                run_cmd(["sudo", "mkdir", "-p", "--", str(hook_dir)])
                run_cmd(["sudo", "install", "-m", "0755", "--", str(staged), str(hook)])

    if not guestfs_kernel_readable(boot_dir, modules_dir):
        print(
            f"Host kernel images in {boot_dir} and {modules_dir}/{os.uname().release}/vmlinuz "
            "are missing or not readable by this user; libguestfs (virt-customize) cannot run.",
            file=sys.stderr,
        )
        sys.exit(1)


def publish_file(source, destination):
    # Atomic install via temp file + hardlink so we don't leave partial files if interrupted
    template = str(destination.parent / ".base.XXXXXX")
    proc = run_cmd(["sudo", "mktemp", template], capture_output=True)
    temp_file = proc.stdout.strip()
    try:
        run_cmd(["sudo", "install", "-m", "0644", "--", str(source), temp_file])
        run_cmd(["sudo", "ln", "--", temp_file, str(destination)])
    finally:
        run_cmd(["sudo", "rm", "-f", "--", temp_file])


def main():
    parser = argparse.ArgumentParser(
        description="Verify Fedora's signed CHECKSUM first; see containment/README.md.",
        add_help=False,
    )
    parser.add_argument("--image-url", dest="image_url", default="")
    parser.add_argument("--sha256", dest="sha256", default="")
    parser.add_argument("--config", dest="config", default=str(DEFAULT_CONFIG_PATH))
    parser.add_argument("--help", "-h", action="store_true")

    args, unknown = parser.parse_known_args()
    if sys.version_info < (3, 11):
        print("Python 3.11+ is required (Ubuntu 22.04 ships 3.10; use Ubuntu 24.04+).", file=sys.stderr)
        sys.exit(1)
    if os.geteuid() == 0:
        print("Run setup as your normal user, not root; it uses sudo where needed.", file=sys.stderr)
        sys.exit(1)

    if args.help:
        print(f"Usage: {sys.argv[0]} --image-url HTTPS_URL --sha256 VERIFIED_SHA256 [--config PATH]")
        print("Verify Fedora's signed CHECKSUM first; see containment/README.md.")
        sys.exit(0)

    if unknown or not args.image_url or not args.sha256:
        print(f"Usage: {sys.argv[0]} --image-url HTTPS_URL --sha256 VERIFIED_SHA256 [--config PATH]", file=sys.stderr)
        print("Verify Fedora's signed CHECKSUM first; see containment/README.md.", file=sys.stderr)
        sys.exit(2)

    image_url = args.image_url
    image_sha256 = args.sha256.lower()

    if not image_url.startswith("https://") or not re.fullmatch(r"[0-9a-fA-F]{64}", image_sha256):
        print("An HTTPS image URL and a verified 64-digit SHA256 are required.", file=sys.stderr)
        sys.exit(2)

    # Validate config (preflight also provides the kernel-readability check)
    sys.path.insert(0, str(SCRIPT_DIR))
    from preflight import guestfs_env, load_vm_config
    config = load_vm_config(args.config)["vm"]
    for key in ("base_image_path", "storage_dir"):
        value = config.get(key)
        if not value or not Path(value).is_absolute() or any(c in str(value) for c in "\n\r\0"):
            print(f"Invalid absolute path: vm.{key}", file=sys.stderr)
            sys.exit(1)
        if Path(value) == Path("/"):
            print(f"Refusing filesystem root for vm.{key}", file=sys.stderr)
            sys.exit(1)

    base_image_path = Path(config["base_image_path"])
    storage_dir = Path(config["storage_dir"])
    receipt_path = Path(str(base_image_path) + ".sha256")
    provisioning_network = config.get("provisioning_network", "default")

    if not (base_image_path.exists() or base_image_path.is_symlink()) and (
        receipt_path.exists() or receipt_path.is_symlink()
    ):
        print("A receipt exists without its image; inspect the incomplete installation.", file=sys.stderr)
        sys.exit(1)

    install_host_packages(parse_os_release())

    # Check for existing image & receipt
    if base_image_path.exists() or base_image_path.is_symlink():
        if base_image_path.is_symlink() or not base_image_path.is_file() or receipt_path.is_symlink() or not receipt_path.is_file():
            print("Existing image needs a regular image and verified checksum receipt; refusing reuse.", file=sys.stderr)
            sys.exit(1)
        expected = receipt_path.read_text(encoding="ascii").strip().lower()
        with base_image_path.open("rb") as stream:
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
        if not re.fullmatch(r"[0-9a-fA-F]{64}", expected) or actual != expected:
            print("Existing base-image checksum mismatch; refusing reuse.", file=sys.stderr)
            sys.exit(1)

        configure_storage(storage_dir, base_image_path)
        ensure_provisioning_network(provisioning_network, storage_dir)
        print("Verified existing base image; no image changes made.")
        sys.exit(0)

    work_dir = Path(tempfile.mkdtemp())
    try:
        print("Downloading base image...")
        download_target = work_dir / "base.qcow2"
        run_cmd([
            "curl", "--fail", "--location", "--proto", "=https", "--proto-redir", "=https",
            "--output", str(download_target), image_url,
        ])

        with download_target.open("rb") as stream:
            actual_sha256 = hashlib.file_digest(stream, "sha256").hexdigest()
        if actual_sha256 != image_sha256:
            print("Downloaded image SHA256 mismatch; no image will be installed.", file=sys.stderr)
            sys.exit(1)

        configure_storage(storage_dir, base_image_path)
        ensure_provisioning_network(provisioning_network, storage_dir)

        # Prompt for root password (or read from stdin in test/script mode)
        password_file = work_dir / "password"
        if sys.stdin.isatty():
            root_pass = getpass.getpass("Enter root password for the Fedora serial console: ")
        else:
            sys.stdout.write("Enter root password for the Fedora serial console: ")
            sys.stdout.flush()
            root_pass = sys.stdin.readline().rstrip("\r\n")

        if not root_pass:
            print("An empty password is not permitted.", file=sys.stderr)
            sys.exit(1)

        fd = os.open(str(password_file), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with open(fd, "w", encoding="utf-8") as pf:
            pf.write(root_pass + "\n")
        del root_pass

        # Build virt-customize arguments
        guest_dir = SCRIPT_DIR.parent / "guest"
        containers_dir = (SCRIPT_DIR.parents[1] / "containers").resolve()

        customize_args = [
            "virt-customize",
            "--no-network",
            "-a", str(download_target),
            "--root-password", f"file:{password_file}",
            "--run-command", 'echo "LANG=en_US.UTF-8" > /etc/locale.conf',
            "--run-command", "touch /etc/sysconfig/firstboot",
            "--run-command", "mkdir -p /etc/containment",
            "--write", "/etc/containment/mode:experiment",
            "--chmod", "0644:/etc/containment/mode",
        ]

        if guest_dir.is_dir():
            if (guest_dir / "guest_control.py").is_file():
                customize_args.extend([
                    "--copy-in", f"{guest_dir / 'guest_control.py'}:/usr/local/bin/",
                    "--chmod", "0755:/usr/local/bin/guest_control.py",
                    "--run-command", (
                        "ln -sf /usr/local/bin/guest_control.py /usr/local/bin/guest-control && "
                        "ln -sf /usr/local/bin/guest_control.py /usr/local/bin/containment-guest-control"
                    ),
                ])

            if (guest_dir / "containment-experiment.service").is_file():
                customize_args.extend([
                    "--copy-in", f"{guest_dir / 'containment-experiment.service'}:/etc/systemd/system/",
                    "--chmod", "0644:/etc/systemd/system/containment-experiment.service",
                ])

        if containers_dir.is_dir():
            customize_args.extend([
                "--copy-in", f"{containers_dir}:/root/",
            ])

        customize_args.extend([
            "--run-command", "systemctl disable initial-setup.service initial-setup-text.service 2>/dev/null || true",
            "--run-command", "systemctl disable containment-experiment.service 2>/dev/null || true",
            "--uninstall", "cloud-init",
        ])

        # Point supermin at /usr/lib/modules when /boot is unreadable (Arch EFI).
        boot_dir, modules_dir = kernel_dirs()
        os.environ.update(guestfs_env(boot_dir, modules_dir))
        run_cmd(customize_args)

        if password_file.exists():
            password_file.unlink()

        with download_target.open("rb") as stream:
            custom_digest = hashlib.file_digest(stream, "sha256").hexdigest()
        receipt_tmp = work_dir / "base.sha256"
        receipt_tmp.write_text(custom_digest + "\n", encoding="ascii")

        publish_file(download_target, base_image_path)
        publish_file(receipt_tmp, receipt_path)

        if shutil.which("restorecon"):
            run_cmd(["sudo", "restorecon", str(base_image_path), str(receipt_path)])

        print("Host setup complete. 'make' activates new libvirt/kvm groups via sg; "
              "for other shells, log out and back in.")

    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
