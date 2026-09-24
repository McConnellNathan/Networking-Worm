import os
import shutil
import sys
import unittest
from unittest.mock import MagicMock, patch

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

    Will return true or false based on if domain is present already
    """
    try:
        domains = conn.listAllDomains(0)
        existing_names = [dom.name() for dom in domains]
        return domain_name in existing_names
    except Exception as e:
        raise PreflightError(f"Failed to query existing libvirt domains: {e}") from e

def run_preflight(domain_name="fedora-server", storage_path="/var/tmp", uri="qemu:///system", min_ram_mb=4096, min_disk_gb=20):
    """Run all preflight checks sequentially.

    Aborts immediately on any failure to ensure no VM operations start
    in an unsafe or misconfigured environment.

    Returns a dictionary with status, uri, domain_name, and domain_exists boolean.
    """
    check_kvm_support()
    conn = check_libvirt_connection(uri=uri)

    try:
        check_system_resources(storage_path, min_ram_mb, min_disk_gb)
        domain_exists = check_existing_domain(conn, domain_name)
    finally:
        conn.close()

    return {
        "status": "success",
        "uri": uri,
        "domain_name": domain_name,
        "domain_exists": domain_exists,
    }


class TestPreflight(unittest.TestCase):

    
    @patch("os.access", return_value=True)
    @patch("os.path.exists", return_value=True)
    def test_check_kvm_support_success(self, mock_exists, mock_access):
        check_kvm_support("/dev/kvm")  # Passes without raising

    @patch("os.path.exists", return_value=False)
    def test_check_kvm_support_missing_device(self, mock_exists):
        with self.assertRaises(HardwareVirtualizationError):
            check_kvm_support("/dev/kvm")

    
    def test_check_libvirt_connection_missing_package(self):
        with patch.dict("sys.modules", {"libvirt": None}):
            with self.assertRaises(DependencyError):
                check_libvirt_connection()

    def test_check_libvirt_connection_success(self):
        mock_libvirt = MagicMock()
        mock_conn = MagicMock()
        mock_libvirt.open.return_value = mock_conn

        with patch.dict("sys.modules", {"libvirt": mock_libvirt}):
            conn = check_libvirt_connection("qemu:///system")
            self.assertEqual(conn, mock_conn)

    
    @patch("shutil.disk_usage")
    def test_check_system_resources_insufficient_disk(self, mock_disk):
        mock_disk.return_value = MagicMock(free=10 * (1024 ** 3))  # 10 GB
        with self.assertRaises(ResourceError):
            check_system_resources("/var/tmp", min_ram_mb=4096, min_disk_gb=20)

    def test_check_existing_domain_found(self):
        mock_conn = MagicMock()
        mock_dom = MagicMock()
        mock_dom.name.return_value = "fedora-server"
        mock_conn.listAllDomains.return_value = [mock_dom]

        self.assertTrue(check_existing_domain(mock_conn, "fedora-server"))

    def test_check_existing_domain_not_found(self):
        mock_conn = MagicMock()
        mock_dom = MagicMock()
        mock_dom.name.return_value = "fedora-server"
        mock_conn.listAllDomains.return_value = [mock_dom]

        self.assertFalse(check_existing_domain(mock_conn, "other-vm"))

    @patch("__main__.check_existing_domain")
    @patch("__main__.check_system_resources")
    @patch("__main__.check_libvirt_connection")
    @patch("__main__.check_kvm_support")
    def test_run_preflight_success(self, mock_kvm, mock_conn, mock_res, mock_dom):
        mock_connection = MagicMock()
        mock_conn.return_value = mock_connection
        mock_dom.return_value = True

        result = run_preflight(domain_name="fedora-server")

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["domain_exists"], True)
        mock_connection.close.assert_called_once()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1].lower() == "test":
        unittest.main(argv=[sys.argv[0]])
    else:
        try:
            result = run_preflight()
            print(f"[PREFLIGHT OK] Host checks passed: {result}")
            sys.exit(0)
        except PreflightError as err:
            print(f"[PREFLIGHT FAIL] {err}", file=sys.stderr)
            sys.exit(1)