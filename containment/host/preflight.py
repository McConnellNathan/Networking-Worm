"""Validate a local Linux host for the configured x86_64 KVM guest.

Use ``run_preflight()`` from Python or run this file with Python 3.11+.
Configuration is read at call time; importing the module needs neither a
configuration file nor installed libvirt or psutil Python packages.

Checks only inspect host state: no VM is defined, created, started, stopped,
or modified. A successful result is a resource/capability snapshot, not a
resource reservation or proof of network isolation (issues #10 and #14).
See the adjacent README.md for configuration and command-line examples.
"""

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
# Linux uapi/linux/kvm.h: _IO(KVMIO, 0x00), a system query, not KVM_CREATE_VM.
KVM_GET_API_VERSION = 0xAE00


class PreflightError(Exception):
    """Base exception for host preflight validation failures."""


class DependencyError(PreflightError):
    """Raised when required host packages or libraries are missing."""


class PreflightPermissionError(PreflightError):
    """Raised when the current user lacks required host permissions."""


class LibvirtConnectionError(PreflightError):
    """Raised when a libvirt connection cannot be opened or closed."""


class ConfigurationError(PreflightError):
    """Raised when VM configuration is missing or invalid."""


class HardwareVirtualizationError(PreflightError):
    """Raised when KVM/hardware acceleration is unavailable."""


class ResourceError(PreflightError):
    """Raised when RAM/storage cannot be inspected or availability is insufficient."""


def _positive_number(value, name, *, integer=False):
    """Return a positive numeric setting, rejecting bools and nonfinite floats."""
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
    """Return a nonblank, NUL-free string without silently changing its value."""
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ConfigurationError(
            f"'{name}' must be a nonempty string without NUL bytes."
        )
    return value


def _storage_path(value):
    """Accept text paths and PathLike objects, reporting invalid input uniformly."""
    try:
        path = os.fspath(value)
    except TypeError as e:
        raise ConfigurationError(
            "'storage_path' must be a string or PathLike object."
        ) from e
    return _nonempty_string(path, "storage_path")


def _validate_libvirt_uri(uri):
    """Reject remote targets because the resource checks inspect this host."""
    if uri not in ("qemu:///system", "qemu:///session"):
        raise ConfigurationError(
            "Host preflight requires local qemu:///system or qemu:///session."
        )


def validate_config(config):
    """Validate a TOML-shaped mapping without inspecting files or host resources.

    Args:
        config: Mapping with a ``vm`` table containing ``name``, ``memory_mb``
            (MiB), ``disk_size_gb`` (GiB), and absolute ``storage_dir``.
            Optional ``vcpus`` and ``base_image_path`` receive value checks;
            the base image's existence and contents are not inspected.
            Optional ``preflight.min_disk_gb`` sets required free GiB.

    Returns:
        The original mapping, unmodified. Unconsumed settings are retained.

    Raises:
        ConfigurationError: Required settings are absent or values are invalid.
    """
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
    """Read and validate VM settings from a UTF-8 TOML file.

    ``config_path`` is a string or path-like object. The default is relative
    to this module; explicit relative paths use the current working directory.
    Returns the parsed mapping described by ``validate_config``. Unreadable
    files, malformed TOML, invalid encoding, and invalid settings raise
    ``ConfigurationError``; file/parse errors retain their original cause.
    """
    try:
        with open(config_path, "rb") as config_file:
            config = tomllib.load(config_file)
    except (OSError, ValueError) as e:
        raise ConfigurationError(
            f"Unable to load VM configuration '{config_path}': {e}"
        ) from e
    return validate_config(config)


def check_kvm_support(dev_path="/dev/kvm"):
    """Find QEMU and query the KVM device API without creating a guest.

    Args:
        dev_path: KVM device path, normally ``/dev/kvm``.

    Returns:
        Path to ``qemu-system-x86_64`` as located on PATH.

    Raises:
        DependencyError: The required QEMU executable is absent from PATH.
        PreflightPermissionError: Device access or the query is denied.
        HardwareVirtualizationError: The device is missing/unusable or its
            API version is unsupported.

    The device descriptor is closed after the query. This checks the kernel
    interface; ``check_libvirt_kvm_support`` additionally checks the selected
    emulator through libvirt. Neither check proves that a future VM will boot.
    """
    qemu_path = shutil.which("qemu-system-x86_64")
    if qemu_path is None:
        raise DependencyError(
            "Required executable 'qemu-system-x86_64' is not on PATH."
        )
    try:
        # Opening the device checks actual access, including ACLs and device policy.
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


def detect_nested_host():
    """Return True for an x86 hypervisor flag, otherwise None (unknown).

    Read /proc/cpuinfo as a best-effort diagnostic. Missing flags or unreadable
    CPU information do not establish a physical host and do not reject KVM.
    """
    try:
        with open("/proc/cpuinfo", encoding="utf-8") as cpuinfo:
            for line in cpuinfo:
                key, _, value = line.partition(":")
                if key.strip() == "flags" and "hypervisor" in value.split():
                    return True
    except OSError:
        pass
    # A hidden hypervisor flag cannot establish that this is a physical host.
    return None


def _libvirt_permission_failure(error, libvirt):
    """Recognize permission/authentication evidence; unknown errors stay generic."""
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
    """Return an open libvirt management connection owned by the caller.

    Only local ``qemu:///system`` and ``qemu:///session`` URIs are accepted;
    the caller must close the returned connection. Opening it does not change
    a VM or establish authorization for every later lifecycle operation.

    Raises:
        ConfigurationError: The URI does not refer to a supported local target.
        DependencyError: libvirt Python bindings cannot be imported.
        PreflightPermissionError: libvirt reports permission/authentication denial.
        LibvirtConnectionError: Another connection failure occurs or no
            connection is returned. Binding errors retain their cause.
    """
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
    """Require libvirt to advertise x86_64 KVM for ``qemu_path``.

    ``conn`` is an open libvirt connection; ownership stays with the caller.
    Query capabilities with virtualization type ``kvm`` and return None on
    success. No fallback to software emulation is attempted.

    Raises:
        PreflightPermissionError: The capability query is denied.
        HardwareVirtualizationError: Capabilities cannot be queried, the XML
            is malformed, or x86_64 KVM is not advertised.
    """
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
    """Return the nearest existing directory without creating storage.

    Follow valid symlinks so disk usage refers to their target filesystem.
    Files and dangling symlinks are rejected. OS inspection errors propagate
    to ``check_system_resources`` for translation to ``ResourceError``.
    """
    path = Path(storage_path).absolute()
    while True:
        try:
            mode = path.stat().st_mode
        except FileNotFoundError:
            # Do not mistake a dangling symlink for an absent directory.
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
    """Return allocatable RAM in MiB, or raise ResourceError if unavailable.

    Prefer psutil's available estimate. If psutil cannot be imported, read
    Linux MemAvailable (reported in KiB); never substitute total RAM.
    """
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
    """Check disk first, then available RAM, without allocating either.

    Args:
        storage_path: Nonempty text path or PathLike object. If absent on disk,
            inspect the nearest existing directory. Relative paths use cwd.
        min_ram_mb: Positive minimum available RAM in MiB; equality passes.
        min_disk_gb: Positive minimum free storage in GiB; equality passes.

    Returns:
        None on success. The standalone defaults are convenience thresholds;
        ``run_preflight`` supplies requirements from the VM configuration.

    Raises:
        ConfigurationError: A path or threshold argument is invalid.
        ResourceError: Storage/RAM cannot be inspected, or availability falls
            below a threshold. Shortfall messages include required and
            available amounts. No capacity is reserved by this check.
    """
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


def check_existing_domain(conn: object, domain_name: str) -> bool:
    """Return whether an active or inactive domain matches ``domain_name``.

    ``conn`` is an open libvirt connection owned by the caller. Existing
    domains are allowed and only their names are read. Libvirt enumeration
    or name-query errors raise ``PreflightError`` with their original cause;
    unexpected programming errors propagate unchanged.
    """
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
    """Validate configuration and host capability, stopping at the first failure.

    Args:
        domain_name: Optional domain name override; defaults to ``vm.name``.
        storage_path: Optional text/PathLike storage override. Relative paths
            use cwd; the configured ``vm.storage_dir`` must be absolute.
        uri: Local ``qemu:///system`` (default) or ``qemu:///session``.
        min_ram_mb: Positive available-RAM override in MiB; defaults to
            ``vm.memory_mb``. Include desired host headroom in the override.
        min_disk_gb: Positive free-space override in GiB. Otherwise use
            ``preflight.min_disk_gb``, or 10% of ``vm.disk_size_gb`` as an
            initial thin-provisioned QCOW2 allocation policy.
        config_path: TOML file to load when ``config`` is None.
        config: Optional TOML-shaped mapping, used instead of ``config_path``.
            The full mapping is validated before overrides are applied.

    Returns:
        A dict with ``status='success'``, ``uri``, ``domain_name``, Boolean
        ``domain_exists`` and ``kvm_available``, ``nested_host`` ('detected' or
        'unknown'), ``storage_path``, ``memory_mb`` (effective required MiB),
        ``disk_size_gb`` (logical GiB), and ``min_disk_gb`` (required free GiB).

    Raises:
        PreflightError: Expected configuration, dependency, permission,
            virtualization, resource, or libvirt failures, using the specific
            subclasses where available. Unexpected programming errors propagate.

    Acquired connections are always closed, including during interruption.
    A close failure raises LibvirtConnectionError unless another exception is
    already propagating; in that case it is attached as an exception note.
    This function performs no VM lifecycle or network isolation operations.
    """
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
    nested = detect_nested_host()
    conn = check_libvirt_connection(uri=uri)
    failure = None
    try:
        check_libvirt_kvm_support(conn, qemu_path)
        check_system_resources(storage_path, min_ram_mb, min_disk_gb)
        domain_exists = check_existing_domain(conn, domain_name)
    except BaseException as e:
        # Preserve interruptions as well as validation errors if cleanup fails.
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
    """Print a preflight result and return 0 on success or 1 on expected failure.

    ``argv`` is an optional argument list; None reads process arguments.
    Argparse handles help and invalid CLI syntax with SystemExit (0 or 2).
    """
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
