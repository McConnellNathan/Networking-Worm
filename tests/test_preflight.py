"""Exercise preflight contracts without a hypervisor or installed libvirt.

Run from the repository root with ``python3 -m unittest discover -s tests -v``.
Device access, libvirt, and resource readings are controlled at their external
boundaries. Temporary directories exercise real filesystem/path behavior.
RunTests isolates check ordering; PreflightFlowTests keeps configuration,
KVM validation, resource validation, and CLI handling connected end to end.

Strict connection doubles expose only inspection and cleanup methods, so an
accidental VM lifecycle call fails the tests. These checks do not establish
real KVM availability, libvirt authorization, or experimental network isolation.
"""

import copy
import errno
import io
import subprocess
import sys
import tempfile
import textwrap
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, call, mock_open, patch

from containment.host import preflight as pf

CONFIG = {
    "vm": {
        "name": "test-fedora",
        "memory_mb": 2048,
        "vcpus": 2,
        "disk_size_gb": 30,
        "base_image_path": "/images/base.qcow2",
        "storage_dir": "/images/guests",
    }
}
CAPABILITIES = """<domainCapabilities>
  <domain>kvm</domain><arch>x86_64</arch>
</domainCapabilities>"""
TOML = """[vm]
name = "test-fedora"
memory_mb = 2048
vcpus = 2
disk_size_gb = 30
base_image_path = "/images/base.qcow2"
storage_dir = "/images/guests"
"""


from tests.helpers import FakeLibvirtError


def connection_stub():
    """Allow only host inspection and cleanup; reject VM lifecycle operations."""
    return MagicMock(spec_set=["getDomainCapabilities", "listAllDomains", "close"])


def libvirt_stub():
    """Build a fresh bindings double for each test without importing libvirt."""
    return SimpleNamespace(
        libvirtError=FakeLibvirtError,
        VIR_ERR_OPERATION_DENIED=29,
        VIR_ERR_AUTH_FAILED=45,
        open=MagicMock(return_value=connection_stub()),
    )


class KvmTests(unittest.TestCase):
    """Check device error classification and descriptor ownership without KVM."""

    def setUp(self):
        self.which = self.enterContext(
            patch.object(pf.shutil, "which", return_value="/usr/bin/qemu-system-x86_64")
        )
        self.open = self.enterContext(patch.object(pf.os, "open", return_value=42))
        self.close = self.enterContext(patch.object(pf.os, "close"))
        self.ioctl = self.enterContext(patch.object(pf.fcntl, "ioctl", return_value=12))

    def test_success_uses_only_api_query_and_closes_device(self):
        self.assertEqual(pf.check_kvm_support(), "/usr/bin/qemu-system-x86_64")
        self.which.assert_called_once_with("qemu-system-x86_64")
        self.open.assert_called_once_with("/dev/kvm", pf.os.O_RDWR | pf.os.O_CLOEXEC)
        self.ioctl.assert_called_once_with(42, 0xAE00, 0)
        self.close.assert_called_once_with(42)

    def test_missing_qemu(self):
        self.which.return_value = None
        with self.assertRaisesRegex(pf.DependencyError, "qemu-system-x86_64"):
            pf.check_kvm_support()
        self.open.assert_not_called()

    def test_missing_kvm(self):
        self.open.side_effect = FileNotFoundError(errno.ENOENT, "missing")
        with self.assertRaisesRegex(
            pf.HardwareVirtualizationError, "/dev/kvm"
        ) as caught:
            pf.check_kvm_support()
        self.assertIs(caught.exception.__cause__, self.open.side_effect)
        self.close.assert_not_called()

    def test_kvm_permission_denied(self):
        for code in (errno.EACCES, errno.EPERM):
            with self.subTest(code=code):
                self.open.side_effect = PermissionError(code, "denied")
                with self.assertRaises(pf.PreflightPermissionError):
                    pf.check_kvm_support()

    def test_kvm_ioctl_failure_still_closes_device(self):
        for code, error_type in (
            (errno.ENODEV, pf.HardwareVirtualizationError),
            (errno.EACCES, pf.PreflightPermissionError),
        ):
            with self.subTest(code=code):
                self.close.reset_mock()
                self.ioctl.side_effect = OSError(code, "unavailable")
                with self.assertRaises(error_type):
                    pf.check_kvm_support()
                self.close.assert_called_once_with(42)

    def test_unsupported_api_version(self):
        self.ioctl.return_value = 11
        with self.assertRaisesRegex(pf.HardwareVirtualizationError, "version"):
            pf.check_kvm_support()
        self.close.assert_called_once_with(42)

    def test_nested_host_is_informational(self):
        for text, expected in (
            ("flags : vmx hypervisor sse\n", True),
            ("flags : vmx sse\n", None),
        ):
            with (
                self.subTest(text=text),
                patch.object(pf, "open", mock_open(read_data=text)),
            ):
                self.assertIs(pf.detect_nested_host(), expected)
        with patch.object(pf, "open", side_effect=OSError("unavailable")):
            self.assertIsNone(pf.detect_nested_host())


class LibvirtTests(unittest.TestCase):
    """Exercise binding failures, connection errors, and capability XML parsing."""

    def setUp(self):
        self.libvirt = libvirt_stub()
        self.enterContext(patch.dict(sys.modules, {"libvirt": self.libvirt}))

    def test_missing_bindings(self):
        with patch.dict(sys.modules, {"libvirt": None}), self.assertRaises(
            pf.DependencyError
        ) as caught:
            pf.check_libvirt_connection()
        self.assertIsInstance(caught.exception.__cause__, ImportError)

    def test_connection_returns_open_management_connection(self):
        self.assertIs(pf.check_libvirt_connection(), self.libvirt.open.return_value)
        self.libvirt.open.assert_called_once_with("qemu:///system")

    def test_session_uri(self):
        pf.check_libvirt_connection("qemu:///session")
        self.libvirt.open.assert_called_once_with("qemu:///session")

    def test_reject_remote_uri_for_local_resource_checks(self):
        with self.assertRaises(pf.ConfigurationError):
            pf.check_libvirt_connection("qemu+ssh://other/system")
        self.libvirt.open.assert_not_called()

    def test_unknown_connection_error(self):
        error = FakeLibvirtError("connection refused")
        self.libvirt.open.side_effect = error
        with self.assertRaisesRegex(
            pf.LibvirtConnectionError, "connection refused"
        ) as caught:
            pf.check_libvirt_connection()
        self.assertIs(caught.exception.__cause__, error)

    def test_null_connection(self):
        self.libvirt.open.return_value = None
        with self.assertRaises(pf.LibvirtConnectionError):
            pf.check_libvirt_connection()

    def test_permission_evidence(self):
        for error in (
            FakeLibvirtError(code=29),
            FakeLibvirtError(code=45),
            FakeLibvirtError("socket: Permission denied"),
        ):
            with self.subTest(error=error):
                self.libvirt.open.side_effect = error
                with self.assertRaises(pf.PreflightPermissionError) as caught:
                    pf.check_libvirt_connection()
                self.assertIs(caught.exception.__cause__, error)

    def test_kvm_capability_success(self):
        conn = connection_stub()
        conn.getDomainCapabilities.return_value = CAPABILITIES
        pf.check_libvirt_kvm_support(conn, "/usr/bin/qemu-system-x86_64")
        self.assertEqual(
            conn.mock_calls,
            [
                call.getDomainCapabilities(
                    "/usr/bin/qemu-system-x86_64", "x86_64", None, "kvm", 0
                )
            ],
        )

    def test_no_software_fallback_or_malformed_capabilities(self):
        for xml in (
            CAPABILITIES.replace("kvm", "qemu"),
            CAPABILITIES.replace("x86_64", "aarch64"),
            "<domainCapabilities/>",
            "bad XML",
            None,
        ):
            with self.subTest(xml=xml):
                conn = connection_stub()
                conn.getDomainCapabilities.return_value = xml
                with self.assertRaises(pf.HardwareVirtualizationError):
                    pf.check_libvirt_kvm_support(conn, "/qemu")

    def test_kvm_capability_query_errors(self):
        for code, error_type in (
            (1, pf.HardwareVirtualizationError),
            (29, pf.PreflightPermissionError),
        ):
            with self.subTest(code=code):
                conn = connection_stub()
                error = FakeLibvirtError("capability query failed", code)
                conn.getDomainCapabilities.side_effect = error
                with self.assertRaises(error_type) as caught:
                    pf.check_libvirt_kvm_support(conn, "/qemu")
                self.assertIs(caught.exception.__cause__, error)


class GuestfsKernelTests(unittest.TestCase):
    """libguestfs runs as the user and must read a host kernel: one in /boot,
    or Arch's copy at /usr/lib/modules/<release>/vmlinuz."""

    RELEASE = "6.9.0-fixture"

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.boot = root / "boot"
        self.modules = root / "modules"
        self.boot.mkdir()
        self.modules.mkdir()
        # Never consult the real host's /usr/lib/modules.
        self.where = {"boot_dir": self.boot, "modules_dir": self.modules, "release": self.RELEASE}

    def kernel(self, name, mode):
        path = self.boot / name
        path.write_bytes(b"kernel")
        path.chmod(mode)
        return path

    def modules_kernel(self, mode):
        path = self.modules / self.RELEASE / "vmlinuz"
        path.parent.mkdir()
        path.write_bytes(b"kernel")
        path.chmod(mode)
        return path

    def test_readable_kernels(self):
        self.kernel("vmlinuz-6.1", 0o644)
        self.kernel("vmlinuz-6.2", 0o755)
        self.assertTrue(pf.guestfs_kernel_readable(**self.where))
        pf.check_guestfs_kernel_access(**self.where)
        self.assertEqual(pf.guestfs_env(**self.where), {})

    @unittest.skipIf(__import__("os").geteuid() == 0, "root can read any file")
    def test_root_only_kernel_fails_with_setup_hint(self):
        self.kernel("vmlinuz-6.1", 0o644)
        self.kernel("vmlinuz-6.2", 0o000)  # stands in for Ubuntu's root-owned 0600
        self.assertFalse(pf.guestfs_kernel_readable(**self.where))
        with self.assertRaisesRegex(pf.PreflightPermissionError, "make setup") as caught:
            pf.check_guestfs_kernel_access(**self.where)
        self.assertIn(str(self.boot), str(caught.exception))
        self.assertIn(str(self.modules), str(caught.exception))

    def test_no_kernel_found(self):
        self.assertFalse(pf.guestfs_kernel_readable(**self.where))
        with self.assertRaisesRegex(pf.DependencyError, "No host kernel") as caught:
            pf.check_guestfs_kernel_access(**self.where)
        self.assertIn(str(self.modules), str(caught.exception))

    @unittest.skipIf(__import__("os").geteuid() == 0, "root can read any file")
    def test_root_only_boot_with_readable_modules_kernel_passes(self):
        # CachyOS: /boot is a FAT EFI partition mounted fmask=0077.
        self.kernel("vmlinuz-linux-cachyos", 0o000)
        modules_kernel = self.modules_kernel(0o644)
        self.assertTrue(pf.guestfs_kernel_readable(**self.where))
        pf.check_guestfs_kernel_access(**self.where)
        self.assertEqual(pf.guestfs_env(**self.where), {
            "SUPERMIN_KERNEL": str(modules_kernel),
            "SUPERMIN_MODULES": str(self.modules / self.RELEASE),
        })

    def test_empty_boot_with_readable_modules_kernel_passes(self):
        modules_kernel = self.modules_kernel(0o644)
        self.assertTrue(pf.guestfs_kernel_readable(**self.where))
        pf.check_guestfs_kernel_access(**self.where)
        self.assertEqual(pf.guestfs_env(**self.where)["SUPERMIN_KERNEL"], str(modules_kernel))

    @unittest.skipIf(__import__("os").geteuid() == 0, "root can read any file")
    def test_unreadable_boot_and_modules_kernels_fail(self):
        self.kernel("vmlinuz-linux", 0o000)
        self.modules_kernel(0o000)
        self.assertFalse(pf.guestfs_kernel_readable(**self.where))
        self.assertEqual(pf.guestfs_env(**self.where), {})
        with self.assertRaises(pf.PreflightPermissionError):
            pf.check_guestfs_kernel_access(**self.where)

    def test_release_defaults_to_the_running_kernel(self):
        self.modules_kernel(0o644)
        with patch.object(pf.os, "uname", return_value=SimpleNamespace(release=self.RELEASE)):
            self.assertTrue(pf.guestfs_kernel_readable(boot_dir=self.boot, modules_dir=self.modules))

    def test_apply_guestfs_env_exports_the_supermin_variables(self):
        with patch.object(pf, "guestfs_env", return_value={"SUPERMIN_KERNEL": "/k"}), \
                patch.dict(pf.os.environ, {}, clear=False):
            pf.apply_guestfs_env()
            self.assertEqual(pf.os.environ["SUPERMIN_KERNEL"], "/k")


class ConfigurationTests(unittest.TestCase):
    """Validate real TOML parsing and settings independently of the host."""

    def test_parse_valid_toml(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "vm.toml"
            path.write_text(TOML, encoding="utf-8")
            self.assertEqual(pf.load_vm_config(path), CONFIG)

    def test_missing_config(self):
        with (
            patch.object(pf, "open", side_effect=FileNotFoundError("missing")),
            self.assertRaisesRegex(pf.ConfigurationError, "fixture.toml") as caught,
        ):
            pf.load_vm_config("fixture.toml")
        self.assertIsInstance(caught.exception.__cause__, FileNotFoundError)

    def test_malformed_toml_and_invalid_encoding(self):
        for content in (b"[vm", b"\xff"):
            with (
                self.subTest(content=content),
                patch.object(pf, "open", mock_open(read_data=content)),
                self.assertRaises(pf.ConfigurationError),
            ):
                pf.load_vm_config()

    def test_invalid_tables(self):
        for config in ({}, [], {"vm": []}, {**CONFIG, "preflight": []}):
            with self.subTest(config=config), self.assertRaises(pf.ConfigurationError):
                pf.validate_config(config)

    def test_missing_required_values(self):
        for key in ("name", "memory_mb", "disk_size_gb", "storage_dir"):
            config = copy.deepcopy(CONFIG)
            del config["vm"][key]
            with (
                self.subTest(key=key),
                self.assertRaisesRegex(pf.ConfigurationError, key),
            ):
                pf.validate_config(config)

    def test_invalid_values(self):
        cases = {
            "name": ("", "  ", 1, "bad\x00name"),
            "storage_dir": ("", 1, "relative/path"),
            "memory_mb": (0, -1, True, "2048", 1.5),
            "disk_size_gb": (0, False, -2, float("inf")),
            "vcpus": (0, True, 1.5),
            "base_image_path": ("", 1),
            "mode": ("", 1, "invalid_mode"),
            "provisioning_network": ("", 1),
        }
        for key, values in cases.items():
            for value in values:
                config = copy.deepcopy(CONFIG)
                config["vm"][key] = value
                with (
                    self.subTest(key=key, value=value),
                    self.assertRaises(pf.ConfigurationError),
                ):
                    pf.validate_config(config)

    def test_thin_disk_threshold_validation(self):
        for value in (0, -1, True, "3", float("inf"), float("nan")):
            config = {**CONFIG, "preflight": {"min_disk_gb": value}}
            with self.subTest(value=value), self.assertRaises(pf.ConfigurationError):
                pf.validate_config(config)
        pf.validate_config({**CONFIG, "preflight": {"min_disk_gb": 2.5}})
        pf.validate_config({**CONFIG, "vm": {**CONFIG["vm"], "mode": "provisioning", "provisioning_network": "custom"}})
        pf.validate_config({**CONFIG, "vm": {**CONFIG["vm"], "mode": "experiment"}})

    def test_import_does_not_read_config(self):
        # A fresh interpreter avoids sys.modules caching concealing import I/O.
        code = textwrap.dedent("""\
            from unittest.mock import patch
            with patch('builtins.open', side_effect=AssertionError('file read')):
                from containment.host import preflight
            """)
        result = subprocess.run(
            [sys.executable, "-B", "-c", code],
            check=False,
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


class ResourceTests(unittest.TestCase):
    """Use real temporary paths and controlled disk/RAM availability snapshots."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.disk = self.enterContext(
            patch.object(
                pf.shutil, "disk_usage", return_value=SimpleNamespace(free=20 * 1024**3)
            )
        )
        self.psutil = SimpleNamespace(
            virtual_memory=MagicMock(
                return_value=SimpleNamespace(
                    available=4096 * 1024**2, total=32768 * 1024**2
                )
            )
        )
        self.enterContext(patch.dict(sys.modules, {"psutil": self.psutil}))

    def test_exact_resource_boundary(self):
        pf.check_system_resources(self.root, 4096, 20)

    def test_invalid_storage_path_is_configuration_error(self):
        for path in (123, b"/images", "", "bad\x00path"):
            with self.subTest(path=path), self.assertRaises(pf.ConfigurationError):
                pf.check_system_resources(path)
        self.disk.assert_not_called()

    def test_insufficient_disk(self):
        self.disk.return_value.free = 2 * 1024**3
        with self.assertRaisesRegex(
            pf.ResourceError, "Required: 3 GiB, Available: 2.00 GiB"
        ):
            pf.check_system_resources(self.root, 2048, 3)
        self.psutil.virtual_memory.assert_not_called()

    def test_available_not_total_ram(self):
        self.psutil.virtual_memory.return_value.available = 1024 * 1024**2
        with self.assertRaisesRegex(
            pf.ResourceError, "Required: 2048 MiB, Available: 1024 MiB"
        ):
            pf.check_system_resources(self.root, 2048, 3)

    def test_nearest_parent_without_creating_directories(self):
        target = self.root / "missing" / "guests"
        pf.check_system_resources(target, 2048, 3)
        self.disk.assert_called_once_with(self.root)
        self.assertFalse(target.parent.exists())

    def test_symlink_target_filesystem(self):
        actual = self.root / "actual"
        actual.mkdir()
        link = self.root / "link"
        link.symlink_to(actual, target_is_directory=True)
        pf.check_system_resources(link / "guests", 2048, 3)
        self.disk.assert_called_once_with(link)

    def test_reject_dangling_symlink(self):
        link = self.root / "link"
        link.symlink_to(self.root / "absent", target_is_directory=True)
        with self.assertRaises(pf.ResourceError):
            pf.check_system_resources(link / "guests")
        self.disk.assert_not_called()

    def test_reject_file_in_storage_path(self):
        target = self.root / "file"
        target.touch()
        for path in (target, target / "child"):
            with self.subTest(path=path), self.assertRaises(pf.ResourceError):
                pf.check_system_resources(path)

    def test_disk_inspection_failure(self):
        self.disk.side_effect = PermissionError("denied")
        with self.assertRaisesRegex(pf.ResourceError, "Unable to inspect") as caught:
            pf.check_system_resources(self.root)
        self.assertIs(caught.exception.__cause__, self.disk.side_effect)

    def test_memavailable_fallback(self):
        with (
            patch.dict(sys.modules, {"psutil": None}),
            patch.object(
                pf,
                "open",
                mock_open(
                    read_data="MemTotal: 33554432 kB\nMemAvailable: 2097152 kB\n"
                ),
            ),
        ):
            pf.check_system_resources(self.root, 2048, 3)
            with self.assertRaisesRegex(pf.ResourceError, "Available: 2048 MiB"):
                pf.check_system_resources(self.root, 4096, 3)

    def test_memavailable_missing_or_invalid_fails_closed(self):
        for text in (
            "MemTotal: 33554432 kB\n",
            "MemAvailable: bad kB\n",
            "MemAvailable: 123 MB\n",
            "MemAvailable: -1 kB\n",
        ):
            with (
                self.subTest(text=text),
                patch.dict(sys.modules, {"psutil": None}),
                patch.object(pf, "open", mock_open(read_data=text)),
                self.assertRaises(pf.ResourceError),
            ):
                pf.check_system_resources(self.root)

    def test_meminfo_unreadable(self):
        with (
            patch.dict(sys.modules, {"psutil": None}),
            patch.object(pf, "open", side_effect=OSError("unreadable")),
            self.assertRaises(pf.ResourceError),
        ):
            pf.check_system_resources(self.root)


class DomainTests(unittest.TestCase):
    """Permit existing domains while surfacing binding and programming errors."""

    def setUp(self):
        self.enterContext(patch.dict(sys.modules, {"libvirt": libvirt_stub()}))

    def test_programming_errors_are_not_reclassified(self):
        conn = connection_stub()
        error = TypeError("incorrect binding invocation")
        conn.listAllDomains.side_effect = error
        with self.assertRaises(TypeError) as caught:
            pf.check_existing_domain(conn, "test-fedora")
        self.assertIs(caught.exception, error)

    def test_existing_and_missing_domain(self):
        conn, domain = connection_stub(), MagicMock(spec_set=["name"])
        domain.name.return_value = "test-fedora"
        conn.listAllDomains.return_value = [domain]
        self.assertIs(pf.check_existing_domain(conn, "test-fedora"), True)
        self.assertIs(pf.check_existing_domain(conn, "another"), False)
        self.assertEqual(domain.mock_calls, [call.name(), call.name()])
        self.assertEqual(
            conn.mock_calls, [call.listAllDomains(0), call.listAllDomains(0)]
        )

    def test_query_and_domain_name_failures(self):
        for failure_location in ("list", "name"):
            conn, domain = connection_stub(), MagicMock(spec_set=["name"])
            conn.listAllDomains.return_value = [domain]
            error = FakeLibvirtError("query denied")
            if failure_location == "list":
                conn.listAllDomains.side_effect = error
            else:
                domain.name.side_effect = error
            with (
                self.subTest(location=failure_location),
                self.assertRaisesRegex(pf.PreflightError, "Failed to query") as caught,
            ):
                pf.check_existing_domain(conn, "test-fedora")
            self.assertIs(caught.exception.__cause__, error)


class RunTests(unittest.TestCase):
    """Isolate fail-fast orchestration, overrides, and connection cleanup."""

    def setUp(self):
        self.libvirt = libvirt_stub()
        self.enterContext(patch.dict(sys.modules, {"libvirt": self.libvirt}))
        self.conn = self.libvirt.open.return_value
        self.conn.getDomainCapabilities.return_value = CAPABILITIES
        self.conn.listAllDomains.return_value = []
        self.kvm = self.enterContext(
            patch.object(pf, "check_kvm_support", return_value="/qemu")
        )
        self.nested = self.enterContext(
            patch.object(pf, "detect_nested_host", return_value=True)
        )
        self.resources = self.enterContext(patch.object(pf, "check_system_resources"))
        self.kernel = self.enterContext(patch.object(pf, "check_guestfs_kernel_access"))

    def test_preflight_checks_host_kernel_is_readable_for_libguestfs(self):
        pf.run_preflight(config=CONFIG)
        self.kernel.assert_called_once_with()

    def test_success_uses_config_and_only_inspection_calls(self):
        for exists in (True, False):
            with self.subTest(exists=exists):
                self.conn.reset_mock()
                domain = MagicMock(spec_set=["name"])
                domain.name.return_value = CONFIG["vm"]["name"]
                self.conn.listAllDomains.return_value = [domain] if exists else []
                result = pf.run_preflight(config=CONFIG)
                self.assertEqual(result["domain_name"], "test-fedora")
                self.assertIs(result["domain_exists"], exists)
                self.assertTrue(result["kvm_available"])
                self.assertEqual(result["nested_host"], "detected")
                self.assertEqual(result["disk_size_gb"], 30)
                self.resources.assert_called_with("/images/guests", 2048, 3.0)
                self.assertEqual(
                    self.conn.mock_calls,
                    [
                        call.getDomainCapabilities("/qemu", "x86_64", None, "kvm", 0),
                        call.listAllDomains(0),
                        call.close(),
                    ],
                )
                self.assertEqual(domain.mock_calls, [call.name()] if exists else [])

    def test_configuration_and_explicit_overrides(self):
        config = {**CONFIG, "preflight": {"min_disk_gb": 7}}
        pf.run_preflight(config=config)
        self.resources.assert_called_with("/images/guests", 2048, 7)
        result = pf.run_preflight(
            "override", Path("/another"), min_ram_mb=8192, min_disk_gb=9, config=config
        )
        self.assertEqual(result["domain_name"], "override")
        self.resources.assert_called_with("/another", 8192, 9)

    def test_explicit_config_path(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "custom.toml"
            path.write_text(TOML, encoding="utf-8")
            result = pf.run_preflight(config_path=path)
        self.assertEqual(result["domain_name"], "test-fedora")
        self.assertEqual(result["memory_mb"], 2048)

    def test_invalid_config_stops_before_hardware(self):
        with self.assertRaises(pf.ConfigurationError):
            pf.run_preflight(config={})
        self.kvm.assert_not_called()
        self.libvirt.open.assert_not_called()

    def test_invalid_overrides_stop_before_hardware(self):
        for overrides in (
            {"min_disk_gb": 0},
            {"min_ram_mb": float("nan")},
            {"domain_name": ""},
        ):
            with (
                self.subTest(overrides=overrides),
                self.assertRaises(pf.ConfigurationError),
            ):
                pf.run_preflight(config=CONFIG, **overrides)
        self.kvm.assert_not_called()

    def test_invalid_storage_override_stops_before_hardware(self):
        with self.assertRaises(pf.ConfigurationError):
            pf.run_preflight(config=CONFIG, storage_path=123)
        self.kvm.assert_not_called()
        self.libvirt.open.assert_not_called()

    def test_invalid_uri_stops_before_hardware(self):
        with self.assertRaises(pf.ConfigurationError):
            pf.run_preflight(config=CONFIG, uri="qemu+ssh://other/system")
        self.kvm.assert_not_called()
        self.libvirt.open.assert_not_called()

    def test_kvm_failure_stops_immediately(self):
        self.kvm.side_effect = pf.HardwareVirtualizationError("no KVM")
        with self.assertRaises(pf.HardwareVirtualizationError):
            pf.run_preflight(config=CONFIG)
        self.nested.assert_not_called()
        self.libvirt.open.assert_not_called()
        self.resources.assert_not_called()

    def test_connection_failure_stops_immediately(self):
        self.libvirt.open.side_effect = FakeLibvirtError()
        with self.assertRaises(pf.LibvirtConnectionError):
            pf.run_preflight(config=CONFIG)
        self.resources.assert_not_called()
        self.assertEqual(self.conn.mock_calls, [])

    def test_capability_failure_closes_and_stops(self):
        self.conn.getDomainCapabilities.return_value = CAPABILITIES.replace(
            "kvm", "qemu"
        )
        with self.assertRaises(pf.HardwareVirtualizationError):
            pf.run_preflight(config=CONFIG)
        self.resources.assert_not_called()
        self.conn.listAllDomains.assert_not_called()
        self.conn.close.assert_called_once_with()

    def test_resource_failure_closes_and_stops(self):
        self.resources.side_effect = pf.ResourceError("insufficient memory")
        with self.assertRaises(pf.ResourceError):
            pf.run_preflight(config=CONFIG)
        self.conn.listAllDomains.assert_not_called()
        self.conn.close.assert_called_once_with()

    def test_domain_query_failure_closes(self):
        self.conn.listAllDomains.side_effect = FakeLibvirtError()
        with self.assertRaises(pf.PreflightError):
            pf.run_preflight(config=CONFIG)
        self.conn.close.assert_called_once_with()

    def test_cleanup_failure_does_not_mask_primary_failure(self):
        original = pf.ResourceError("insufficient memory")
        self.resources.side_effect = original
        self.conn.close.side_effect = FakeLibvirtError("close failed")
        with self.assertRaises(pf.ResourceError) as caught:
            pf.run_preflight(config=CONFIG)
        self.assertIs(caught.exception, original)
        self.assertIn("close failed", original.__notes__[0])

    def test_cleanup_failure_without_primary_error(self):
        self.conn.close.side_effect = FakeLibvirtError("close failed")
        with self.assertRaises(pf.LibvirtConnectionError):
            pf.run_preflight(config=CONFIG)


class PreflightFlowTests(unittest.TestCase):
    """Connect real checks to TOML fixtures, mocking only external host access."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.storage = self.root / "guests" / "fedora"
        self.config_path = self.root / "vm.toml"
        self.config_path.write_text(
            TOML.replace("/images/guests", str(self.storage))
            + "\n[preflight]\nmin_disk_gb = 5\n",
            encoding="utf-8",
        )
        self.libvirt = libvirt_stub()
        self.conn = self.libvirt.open.return_value
        self.conn.getDomainCapabilities.return_value = CAPABILITIES
        self.conn.listAllDomains.return_value = []
        self.memory = SimpleNamespace(available=3072 * 1024**2, total=8192 * 1024**2)
        psutil = SimpleNamespace(virtual_memory=lambda: self.memory)
        self.enterContext(
            patch.dict(sys.modules, {"libvirt": self.libvirt, "psutil": psutil})
        )
        self.enterContext(
            patch.object(pf.shutil, "which", return_value="/usr/bin/qemu-system-x86_64")
        )
        self.enterContext(patch.object(pf.os, "open", return_value=42))
        self.enterContext(patch.object(pf, "check_guestfs_kernel_access"))
        self.close_device = self.enterContext(patch.object(pf.os, "close"))
        self.ioctl = self.enterContext(patch.object(pf.fcntl, "ioctl", return_value=12))
        self.disk = self.enterContext(
            patch.object(
                pf.shutil,
                "disk_usage",
                return_value=SimpleNamespace(
                    total=10 * 1024**3, used=4 * 1024**3, free=6 * 1024**3,
                ),
            )
        )

        def read_host_file(path, *args, **kwargs):
            # Keep TOML file I/O real while controlling the optional CPU hint.
            if path == "/proc/cpuinfo":
                return io.StringIO("flags : vmx hypervisor\n")
            return open(path, *args, **kwargs)

        self.enterContext(patch.object(pf, "open", side_effect=read_host_file))

    def test_configured_requirements_pass_without_creating_storage(self):
        result = pf.run_preflight(config_path=self.config_path)

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["domain_name"], "test-fedora")
        self.assertIs(result["domain_exists"], False)
        self.assertEqual(result["nested_host"], "detected")
        self.assertEqual(result["memory_mb"], 2048)
        self.assertEqual(result["min_disk_gb"], 5)
        self.assertEqual(result["storage_path"], str(self.storage))
        self.assertFalse(self.storage.parent.exists())
        self.disk.assert_called_once_with(self.root)
        self.ioctl.assert_called_once_with(42, 0xAE00, 0)
        self.close_device.assert_called_once_with(42)
        self.assertEqual(
            self.conn.mock_calls,
            [
                call.getDomainCapabilities(
                    "/usr/bin/qemu-system-x86_64", "x86_64", None, "kvm", 0
                ),
                call.listAllDomains(0),
                call.close(),
            ],
        )

    def test_cli_reports_real_memory_failure_and_closes_connection(self):
        self.memory.available = 1024 * 1024**2
        output, errors = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            status = pf.main(["--config", str(self.config_path)])

        self.assertEqual(status, 1)
        self.assertEqual(output.getvalue(), "")
        self.assertIn("PREFLIGHT FAIL", errors.getvalue())
        self.assertIn("Required: 2048 MiB", errors.getvalue())
        self.assertIn("Available: 1024 MiB", errors.getvalue())
        self.conn.listAllDomains.assert_not_called()
        self.conn.close.assert_called_once_with()
        self.close_device.assert_called_once_with(42)


class CliTests(unittest.TestCase):
    """Check argument forwarding, exit status, and user-facing diagnostics."""

    def test_success_and_options(self):
        output = io.StringIO()
        with (
            patch.object(
                pf, "run_preflight", return_value={"status": "success"}
            ) as run,
            redirect_stdout(output),
        ):
            self.assertEqual(
                pf.main(["--config", "custom.toml", "--min-disk-gb", "5"]), 0
            )
        run.assert_called_once_with(
            config_path=Path("custom.toml"), uri="qemu:///system", min_disk_gb=5
        )
        self.assertIn("PREFLIGHT OK", output.getvalue())

    def test_failure_returns_nonzero(self):
        output = io.StringIO()
        with (
            patch.object(
                pf, "run_preflight", side_effect=pf.ResourceError("out of RAM")
            ),
            redirect_stderr(output),
        ):
            self.assertEqual(pf.main([]), 1)
        self.assertIn("[PREFLIGHT FAIL] out of RAM", output.getvalue())

    def test_script_missing_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(Path(pf.__file__).resolve()),
                    "--config",
                    str(Path(directory) / "absent.toml"),
                ],
                check=False,
                cwd=directory,
                capture_output=True,
                text=True,
                timeout=10,
            )
        self.assertEqual(result.returncode, 1)
        self.assertIn("PREFLIGHT FAIL", result.stderr)
        self.assertNotIn("Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()
