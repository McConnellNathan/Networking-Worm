"""Host environment checks before starting the KVM VM."""

import argparse
import errno
import fcntl
import math
import os
import shutil
import stat
import sys
import tomllib
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from pathlib import Path

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "vm.toml"
# ioctl query constant for KVM version check
KVM_GET_API_VERSION = 0xAE00


class PreflightError(Exception):
    pass


class DependencyError(PreflightError):
    pass


class PreflightPermissionError(PreflightError):
    pass


class LibvirtConnectionError(PreflightError):
    pass


class ConfigurationError(PreflightError):
    pass


class HardwareVirtualizationError(PreflightError):
    pass


class ResourceError(PreflightError):
    pass


def _positive_number(value, name, *, integer=False):
    valid_type = type(value) is int if integer else type(value) in (int, float)
    if (
        not valid_type
        or value <= 0
        or (isinstance(value, float) and not math.isfinite(value))
    ):
        kind = "integer" if integer else "number"
        raise ConfigurationError(f"'{name}' must be a positive finite {kind}.")
    return value


def _nonempty_string(value, name):
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ConfigurationError(
            f"'{name}' must be a nonempty string without NUL bytes."
        )
    return value


def _storage_path(value):
    try:
        path = os.fspath(value)
    except TypeError as e:
        raise ConfigurationError(
            "'storage_path' must be a string or PathLike object."
        ) from e
    return _nonempty_string(path, "storage_path")


def _validate_libvirt_uri(uri):
    if uri not in ("qemu:///system", "qemu:///session"):
        raise ConfigurationError(
            "Host preflight requires local qemu:///system or qemu:///session."
        )


def validate_config(config):
    """Check required fields and types in the loaded vm.toml."""
    if not isinstance(config, Mapping) or not isinstance(config.get("vm"), Mapping):
        raise ConfigurationError("Configuration requires a [vm] table.")
    vm = config["vm"]
    for key in ("name", "storage_dir"):
        _nonempty_string(vm.get(key), f"vm.{key}")

    if not Path(vm["storage_dir"]).is_absolute():
        raise ConfigurationError("'vm.storage_dir' must be an absolute path.")

    for key in ("memory_mb", "disk_size_gb"):
        _positive_number(vm.get(key), f"vm.{key}", integer=True)

    if "vcpus" in vm:
        _positive_number(vm["vcpus"], "vm.vcpus", integer=True)

    if "base_image_path" in vm:
        _nonempty_string(vm["base_image_path"], "vm.base_image_path")

    if "mode" in vm:
        mode = _nonempty_string(vm["mode"], "vm.mode")
        if mode not in ("experiment", "provisioning"):
            raise ConfigurationError("vm.mode must be 'experiment' or 'provisioning'.")

    if "provisioning_network" in vm:
        _nonempty_string(vm["provisioning_network"], "vm.provisioning_network")

    settings = config.get("preflight", {})

    if not isinstance(settings, Mapping):
        raise ConfigurationError("[preflight] must be a table.")

    if "min_disk_gb" in settings:
        _positive_number(settings["min_disk_gb"], "preflight.min_disk_gb")
    return config


def load_vm_config(config_path=DEFAULT_CONFIG_PATH):
    """Load and validate vm.toml configuration."""
    try:
        with open(config_path, "rb") as config_file:
            config = tomllib.load(config_file)
    except (OSError, ValueError) as e:
        raise ConfigurationError(
            f"Unable to load VM configuration '{config_path}': {e}"
        ) from e
    return validate_config(config)


def check_kvm_support(dev_path="/dev/kvm"):
    """Verify /dev/kvm is accessible and qemu is on PATH."""
    qemu_path = shutil.which("qemu-system-x86_64")
    if qemu_path is None:
        raise DependencyError(
            "Required executable 'qemu-system-x86_64' is not on PATH."
        )
    try:
        # Check read/write permissions directly
        fd = os.open(dev_path, os.O_RDWR | os.O_CLOEXEC)
        try:
            version = fcntl.ioctl(fd, KVM_GET_API_VERSION, 0)
        finally:
            os.close(fd)
    except OSError as e:
        if e.errno in (errno.EACCES, errno.EPERM):
            raise PreflightPermissionError(
                f"Current user lacks read/write access to '{dev_path}': {e}. "
                "Check kvm group membership and host device access policy."
            ) from e
        raise HardwareVirtualizationError(
            f"KVM device '{dev_path}' is missing or unusable: {e}. "
            "Check hardware virtualization and, on virtual hosts, nested KVM support."
        ) from e
    if version != 12:
        raise HardwareVirtualizationError(
            f"Unsupported KVM API version: {version}; expected 12."
        )
    return qemu_path


def _kernel_locations(boot_dir, modules_dir, release):
    """The /boot kernels and the per-release copy Arch keeps under /usr/lib/modules."""
    release = release or os.uname().release
    modules_kernel = Path(modules_dir) / release / "vmlinuz"
    return sorted(Path(boot_dir).glob("vmlinuz-*")), modules_kernel


def _readable_kernels(boot_dir, modules_dir, release):
    """(every /boot kernel is readable, the readable modules kernel or None)."""
    boot_kernels, modules_kernel = _kernel_locations(boot_dir, modules_dir, release)
    boot_ok = bool(boot_kernels) and all(os.access(kernel, os.R_OK) for kernel in boot_kernels)
    modules_ok = modules_kernel.is_file() and os.access(modules_kernel, os.R_OK)
    return boot_ok, modules_kernel if modules_ok else None


def guestfs_kernel_readable(boot_dir=Path("/boot"), modules_dir=Path("/usr/lib/modules"), release=None):
    """True when libguestfs, as this user, can read a host kernel.

    Either every kernel in boot_dir is readable, or the running kernel's copy at
    modules_dir/<release>/vmlinuz is. Arch-based hosts (CachyOS) often mount a
    root-only FAT EFI partition at /boot, so only the modules copy is readable.
    """
    boot_ok, modules_kernel = _readable_kernels(boot_dir, modules_dir, release)
    return boot_ok or modules_kernel is not None


def guestfs_env(boot_dir=Path("/boot"), modules_dir=Path("/usr/lib/modules"), release=None):
    """Environment that points supermin at the readable modules kernel, or {}.

    Set only when the /boot kernels are missing or unreadable but the modules
    copy is readable: supermin might otherwise pick an unreadable /boot kernel.
    """
    boot_ok, modules_kernel = _readable_kernels(boot_dir, modules_dir, release)
    if boot_ok or modules_kernel is None:
        return {}
    return {"SUPERMIN_KERNEL": str(modules_kernel), "SUPERMIN_MODULES": str(modules_kernel.parent)}


def apply_guestfs_env():
    """Export guestfs_env() into os.environ, once per process.

    Called by the entry points that lead to libguestfs (setup, provisioning,
    experiments); every child process (virt-customize, virt-copy-out, virt-ls)
    inherits it.
    """
    os.environ.update(guestfs_env())


def check_guestfs_kernel_access(boot_dir=Path("/boot"), modules_dir=Path("/usr/lib/modules"), release=None):
    """libguestfs (virt-customize, virt-copy-out) boots the host kernel as this user.

    It needs either readable /boot/vmlinuz-* kernels or a readable
    /usr/lib/modules/<running release>/vmlinuz. Ubuntu installs the /boot kernels
    root-only, and host setup makes them readable; Arch-based hosts may have a
    root-only EFI /boot but keep a readable modules copy.
    """
    boot_kernels, modules_kernel = _kernel_locations(boot_dir, modules_dir, release)
    if not boot_kernels and not modules_kernel.is_file():
        raise DependencyError(
            f"No host kernel found: neither vmlinuz-* in '{boot_dir}' nor '{modules_kernel}'; "
            "libguestfs needs one."
        )
    if not guestfs_kernel_readable(boot_dir, modules_dir, release):
        raise PreflightPermissionError(
            f"Host kernel images in '{boot_dir}' and '{modules_kernel}' are not readable by "
            "this user, so libguestfs cannot provision the VM or copy results out. Run 'make setup'."
        )


def detect_nested_host():
    """Check /proc/cpuinfo for hypervisor flag."""
    try:
        with open("/proc/cpuinfo", encoding="utf-8") as cpuinfo:
            for line in cpuinfo:
                key, _, value = line.partition(":")
                if key.strip() == "flags" and "hypervisor" in value.split():
                    return True
    except OSError:
        pass
    return None


def _libvirt_permission_failure(error, libvirt):
    codes = {
        getattr(libvirt, name, None)
        for name in ("VIR_ERR_OPERATION_DENIED", "VIR_ERR_AUTH_FAILED")
    }
    codes.discard(None)
    return error.get_error_code() in codes or any(
        phrase in str(error).lower()
        for phrase in (
            "permission denied",
            "not authorized",
            "authentication failed",
            "access denied",
        )
    )


def check_libvirt_connection(uri="qemu:///system"):
    """Open a connection to libvirt."""
    _validate_libvirt_uri(uri)
    try:
        import libvirt
    except ImportError as e:
        raise DependencyError(
            "The 'libvirt' Python package is not installed. "
            "Install python3-libvirt or libvirt-python."
        ) from e
    try:
        conn = libvirt.open(uri)
    except libvirt.libvirtError as e:
        error_type = (
            PreflightPermissionError
            if _libvirt_permission_failure(e, libvirt)
            else LibvirtConnectionError
        )
        raise error_type(f"Unable to connect to libvirt at '{uri}': {e}") from e
    if conn is None:
        raise LibvirtConnectionError(
            f"Failed to open connection to libvirt URI '{uri}'."
        )
    return conn


def check_libvirt_kvm_support(conn, qemu_path):
    """Make sure libvirt has kvm domain capabilities for x86_64."""
    import libvirt

    try:
        capabilities = conn.getDomainCapabilities(qemu_path, "x86_64", None, "kvm", 0)
    except libvirt.libvirtError as e:
        error_type = (
            PreflightPermissionError
            if _libvirt_permission_failure(e, libvirt)
            else HardwareVirtualizationError
        )
        raise error_type(
            f"Unable to verify libvirt KVM capabilities for '{qemu_path}': {e}"
        ) from e
    try:
        root = ET.fromstring(capabilities)
    except (ET.ParseError, TypeError) as e:
        raise HardwareVirtualizationError(
            "Libvirt returned invalid KVM capability XML."
        ) from e
    if (
        root.tag != "domainCapabilities"
        or root.findtext("domain") != "kvm"
        or root.findtext("arch") != "x86_64"
    ):
        raise HardwareVirtualizationError(
            "Libvirt does not advertise x86_64 KVM acceleration; software emulation is not allowed."
        )


def _existing_storage_parent(storage_path):
    path = Path(storage_path).absolute()
    while True:
        try:
            mode = path.stat().st_mode
        except FileNotFoundError:
            if path.is_symlink() or path == path.parent:
                raise ResourceError(
                    f"Storage path '{storage_path}' cannot be resolved."
                )
            path = path.parent
            continue
        if not stat.S_ISDIR(mode):
            raise ResourceError(f"Storage path '{path}' is not a directory.")
        return path


def _available_ram_mb():
    try:
        import psutil
    except ImportError:
        try:
            with open("/proc/meminfo", encoding="utf-8") as meminfo:
                for line in meminfo:
                    if line.startswith("MemAvailable:"):
                        fields = line.split()
                        if len(fields) != 3 or fields[2] != "kB":
                            raise ValueError("invalid MemAvailable units")
                        available_kb = int(fields[1])
                        if available_kb < 0:
                            raise ValueError("negative MemAvailable")
                        return available_kb / 1024
        except (OSError, ValueError) as e:
            raise ResourceError(f"Unable to read available host memory: {e}") from e
        raise ResourceError(
            "/proc/meminfo has no MemAvailable; install psutil or use a supported Linux kernel."
        )
    try:
        return psutil.virtual_memory().available / (1024**2)
    except (OSError, ValueError) as e:
        raise ResourceError(f"Unable to determine available host memory: {e}") from e


def check_system_resources(storage_path, min_ram_mb=4096, min_disk_gb=20):
    """Verify host has enough free disk and RAM."""
    _positive_number(min_ram_mb, "min_ram_mb")
    _positive_number(min_disk_gb, "min_disk_gb")
    storage_path = _storage_path(storage_path)
    try:
        existing_path = _existing_storage_parent(storage_path)
        free_gb = shutil.disk_usage(existing_path).free / (1024**3)
    except OSError as e:
        raise ResourceError(
            f"Unable to inspect storage target '{storage_path}': {e}"
        ) from e
    if free_gb < min_disk_gb:
        raise ResourceError(
            f"Insufficient disk space for '{storage_path}' (checked '{existing_path}'). "
            f"Required: {min_disk_gb:g} GiB, Available: {free_gb:.2f} GiB"
        )
    available_ram_mb = _available_ram_mb()
    if available_ram_mb < min_ram_mb:
        raise ResourceError(
            f"Insufficient available host memory. Required: {min_ram_mb:g} MiB, "
            f"Available: {available_ram_mb:.0f} MiB"
        )


def check_existing_domain(conn, domain_name):
    import libvirt

    try:
        return domain_name in [dom.name() for dom in conn.listAllDomains(0)]
    except libvirt.libvirtError as e:
        raise PreflightError(f"Failed to query existing libvirt domains: {e}") from e


def run_preflight(
    domain_name=None,
    storage_path=None,
    uri="qemu:///system",
    min_ram_mb=None,
    min_disk_gb=None,
    *,
    config_path=DEFAULT_CONFIG_PATH,
    config=None,
):
    """Run all host preflight checks and return status dict."""
    config = load_vm_config(config_path) if config is None else validate_config(config)
    vm = config["vm"]
    domain_name = (
        vm["name"]
        if domain_name is None
        else _nonempty_string(domain_name, "domain_name")
    )
    storage_path = _storage_path(
        vm["storage_dir"] if storage_path is None else storage_path
    )
    min_ram_mb = (
        vm["memory_mb"]
        if min_ram_mb is None
        else _positive_number(min_ram_mb, "min_ram_mb")
    )
    if min_disk_gb is None:
        min_disk_gb = config.get("preflight", {}).get(
            "min_disk_gb", vm["disk_size_gb"] * 0.1
        )
    _positive_number(min_disk_gb, "min_disk_gb")
    _validate_libvirt_uri(uri)
    qemu_path = check_kvm_support()
    check_guestfs_kernel_access()
    nested = detect_nested_host()
    conn = check_libvirt_connection(uri=uri)
    failure = None
    try:
        check_libvirt_kvm_support(conn, qemu_path)
        check_system_resources(storage_path, min_ram_mb, min_disk_gb)
        domain_exists = check_existing_domain(conn, domain_name)
    except BaseException as e:
        failure = e
        raise
    finally:
        try:
            conn.close()
        except Exception as e:
            if failure is None:
                raise LibvirtConnectionError(
                    f"Failed to close libvirt connection: {e}"
                ) from e
            failure.add_note(f"Also failed to close libvirt connection: {e}")
    return {
        "status": "success",
        "uri": uri,
        "domain_name": domain_name,
        "domain_exists": domain_exists,
        "kvm_available": True,
        "nested_host": "detected" if nested else "unknown",
        "storage_path": str(storage_path),
        "memory_mb": min_ram_mb,
        "disk_size_gb": vm["disk_size_gb"],
        "min_disk_gb": min_disk_gb,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    parser.add_argument("--uri", default="qemu:///system")
    parser.add_argument(
        "--min-disk-gb",
        type=float,
        help="Required free GiB for the thin-provisioned disk",
    )
    args = parser.parse_args(argv)
    try:
        result = run_preflight(
            config_path=args.config, uri=args.uri, min_disk_gb=args.min_disk_gb
        )
    except PreflightError as err:
        print(f"[PREFLIGHT FAIL] {err}", file=sys.stderr)
        return 1
    print(f"[PREFLIGHT OK] Host checks passed: {result}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
