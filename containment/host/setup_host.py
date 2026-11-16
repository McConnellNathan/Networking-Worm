#!/usr/bin/env python3
"""Host setup script: installs virtualization packages, configures permissions, and customizes base image."""

import argparse
import getpass
import hashlib
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = SCRIPT_DIR.parent / "config" / "vm.toml"


def run_cmd(cmd, check=True, capture_output=False, text=True):
    return subprocess.run(cmd, check=check, capture_output=capture_output, text=text)


def check_storage_parents(paths):
    # libvirt's QEMU process needs traverse (+x) permissions on parent directories
    for configured in paths:
        for parent in (configured.parent, *configured.parent.parents):
            if not parent.is_dir() or not (parent.stat().st_mode & stat.S_IXOTH):
                print(f"Parent directory lacks search permission for libvirt QEMU: {parent}", file=sys.stderr)
                sys.exit(1)


def configure_storage(storage_dir, base_image_path):
    run_cmd(["sudo", "mkdir", "-p", "--", str(storage_dir), str(base_image_path.parent)])
    check_storage_parents([storage_dir, base_image_path])
    user = os.environ.get("USER", "root")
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
        pkg_manager = "apt"
    elif distro == "fedora" or "fedora" in like:
        pkg_manager = "dnf"
    else:
        print(f"Unsupported host distribution: {distro or 'unknown'}", file=sys.stderr)
        sys.exit(1)

    if not shutil.which(pkg_manager):
        print(f"Required host package manager '{pkg_manager}' is unavailable.", file=sys.stderr)
        sys.exit(1)

    return pkg_manager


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

    # Validate config
    sys.path.insert(0, str(SCRIPT_DIR))
    from preflight import load_vm_config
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
        print("Verified existing base image; no image changes made.")
        sys.exit(0)

    if receipt_path.exists() or receipt_path.is_symlink():
        print("A receipt exists without its image; inspect the incomplete installation.", file=sys.stderr)
        sys.exit(1)

    pkg_manager = parse_os_release()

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

        print("Installing host dependencies and configuring libvirt...")
        if pkg_manager == "apt":
            run_cmd(["sudo", "apt", "update"])
            run_cmd([
                "sudo", "apt", "install", "-y",
                "qemu-kvm", "qemu-utils", "libvirt-daemon-system", "libvirt-clients",
                "python3-libvirt", "guestfs-tools",
            ])
            run_cmd(["sudo", "systemctl", "enable", "--now", "libvirtd"])
        else:
            run_cmd([
                "sudo", "dnf", "install", "-y",
                "qemu-kvm", "qemu-img", "libvirt-daemon-kvm", "libvirt-client",
                "python3-libvirt", "guestfs-tools",
            ])
            for req in ("qemu-system-x86_64", "qemu-img", "virsh", "virt-customize"):
                if not shutil.which(req):
                    print(f"Fedora host package installation did not provide {req}.", file=sys.stderr)
                    sys.exit(1)
            run_cmd(["sudo", "systemctl", "enable", "--now", "virtqemud.socket", "virtlogd.socket", "virtlockd.socket"])

        user = os.environ.get("USER", "root")
        run_cmd(["sudo", "usermod", "-aG", "libvirt,kvm", user])

        configure_storage(storage_dir, base_image_path)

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

        print("Host setup complete. Log out and back in to refresh group membership.")

    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
