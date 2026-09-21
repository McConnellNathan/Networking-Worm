import os
import shutil

class PreflightError(Exception):
    """Base exception for host preflight validation failures."""
    pass


class DependencyError(PreflightError):
    """Raised when required host packages or libraries are missing."""
    pass


class PermissionError(PreflightError):
    """Raised when the current user lacks required host permissions."""
    pass


class HardwareVirtualizationError(PreflightError):
    """Raised when KVM/hardware acceleration is unavailable."""
    pass


class ResourceError(PreflightError):
    """Raised when available system RAM or disk space is insufficient."""
    pass


class DomainConflictError(PreflightError):
    """Raised when a libvirt domain with the project name already exists."""
    pass


def check_kvm_support(dev_path="/dev/kvm"):
    """Verifies that /dev/kvm exists and is accessible.
    
    Does not allow silent fallback to QEMU software emulation.
    """

    if not os.path.exists(dev_path):
        raise HardwareVirtualizationError(
            f"KVM device node '{dev_path}' missing. Hardware acceleration unavailable."
        )

    if not os.access(dev_path, os.R_OK | os.W_OK):
        raise PermissionError(
            f"Current user lacks read/write access to '{dev_path}'. "
            "Ensure the user belongs to the 'kvm' or 'libvirt' group."
        )


def check_libvirt_connection(uri="qemu:///system"):
    """Validates libvirt Python package availability and host connection
    
    Distinguishes missing python bindings from daemon connectivity issues
    """
    try:
        import libvirt
    except ImportError as e:
        raise DependencyError(
            "The 'libvirt' Python package is not installed. "
            "Install python3-libvirt or libvirt-python."
        ) from e

    try:
        conn = libvirt.open(uri)
        if conn is None:
            raise PermissionError(f"Failed to open connection to libvirt URI '{uri}'.")
        return conn
    except libvirt.libvirtError as e:
        raise PermissionError(
            f"Unable to connect to libvirt at '{uri}': {e}"
        ) from e


def check_system_resources(storage_path,min_ram_mb = 4096,min_disk_gb = 20):
    """Validates host free disk space and system memory"""
    
    try:
        usage = shutil.disk_usage(storage_path)
        free_gb = usage.free / (1024 ** 3)
        if free_gb < min_disk_gb:
            raise ResourceError(
                f"Insufficient disk space on '{storage_path}'. "
                f"Required: {min_disk_gb} GB, Available: {free_gb:.2f} GB"
            )
    except FileNotFoundError as e:
        raise ResourceError(f"Storage target directory does not exist: {storage_path}") from e

    # System memory check
    try:
        import psutil
        total_ram_mb = psutil.virtual_memory().total / (1024 ** 2)
    except ImportError:
        try:
            mem_bytes = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
            total_ram_mb = mem_bytes / (1024 ** 2)
        except (ValueError, AttributeError) as e:
            raise ResourceError("Unable to determine physical host memory.") from e

    if total_ram_mb < min_ram_mb:
        raise ResourceError(
            f"Host memory is lower than minimum requirement. "
            f"Required: {min_ram_mb} MB, Total: {total_ram_mb:.0f} MB"
        )


def check_existing_domain(conn: object, domain_name: str) -> bool:
    """Checks whether a domain named for the project already exists in libvirt
    
    Inspects both active and inactive domains without altering state
    """
    try:
        # listAllDomains flags: 0 retrieves both active and inactive domains
        domains = conn.listAllDomains(0)
        existing_names = [dom.name() for dom in domains]
        if domain_name in existing_names:
            raise DomainConflictError(
                f"A libvirt domain named '{domain_name}' already exists."
            )
    except Exception as e:
        if isinstance(e, DomainConflictError):
            raise
        raise PreflightError(f"Failed to query existing libvirt domains: {e}") from e

    return False

def run_preflight(domain_name = "containment-vm",storage_path = "/var/tmp", uri = "qemu:///system",min_ram_mb = 4096,min_disk_gb = 20):
    """Run all preflight checks sequentially

    Aborts immediately on any failure to ensure no VM operations start
    in an unsafe or misconfigured environment
    """
    check_kvm_support()
    conn = check_libvirt_connection(uri=uri)

    try:
        check_system_resources(storage_path, min_ram_mb, min_disk_gb)
        check_existing_domain(conn, domain_name)
    finally:
        conn.close()

    return {"status": "success", "uri": uri, "domain_name": domain_name}

if __name__ == "__main__":
    import sys # can remove this later when not testing things
    try:
        result = run_preflight()
        print(f"[PREFLIGHT OK] Host checks passed: {result}")
        sys.exit(0)
    except PreflightError as err:
        print(f"[PREFLIGHT FAIL] {err}", file=sys.stderr)
        sys.exit(1)