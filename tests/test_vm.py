"""VM regression tests: fake libvirt, fake qemu-img, and temporary files only.

Run with python3 -m unittest discover -s tests -p 'test_vm.py' -v.
The initial suite is deliberately runnable against PR #19's original manager.
No test invokes a real hypervisor, sudo, or host networking operation.
"""

import copy
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import importlib
import io
import json
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
import xml.etree.ElementTree as ET

from containment.host import preflight


class LibvirtError(Exception):
    def __init__(self, message="libvirt failure", code=1):
        super().__init__(message)
        self.code = code

    def get_error_code(self):
        return self.code


def bindings():
    return SimpleNamespace(
        libvirtError=LibvirtError, VIR_ERR_NO_DOMAIN=42,
        VIR_DOMAIN_XML_INACTIVE=2, VIR_ERR_OPERATION_DENIED=29,
        VIR_ERR_AUTH_FAILED=45, open=MagicMock(),
    )


class VMTests(unittest.TestCase):
    """Exercise the public manager API with real configuration and controlled I/O."""

    def setUp(self):
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.base = self.root / "base.qcow2"
        self.base.write_bytes(b"trusted fixture base")
        self.base.with_suffix(".qcow2.sha256").write_text(
            hashlib.sha256(self.base.read_bytes()).hexdigest() + "\n")
        self.storage = self.root / "guests"
        self.overlay = self.storage / "test-fedora.qcow2"
        self.path = self.root / "vm.toml"
        self.config = {"vm": {"name": "test-fedora", "memory_mb": 2048,
            "vcpus": 2, "disk_size_gb": 30, "base_image_path": str(self.base),
            "storage_dir": str(self.storage)}, "preflight": {"min_disk_gb": 3}}
        self.write_config()
        self.libvirt = bindings()
        self.conn = MagicMock(spec_set=["lookupByName", "defineXML", "close"])
        self.libvirt.open.return_value = self.conn
        self.enterContext(patch.dict(sys.modules, {"libvirt": self.libvirt}))
        self.vm = importlib.import_module("containment.host.vm")
        # The original module imports bindings eagerly; keep its captured reference fake.
        if hasattr(self.vm, "libvirt"):
            self.enterContext(patch.object(self.vm, "libvirt", self.libvirt))
        self.preflight = self.enterContext(patch.object(
            preflight, "run_preflight", return_value={"status": "success"}))
        self.connect = self.enterContext(patch.object(
            preflight, "check_libvirt_connection", return_value=self.conn))
        self.conn.lookupByName.side_effect = LibvirtError("no domain", 42)
        self.domain = MagicMock(spec_set=["XMLDesc", "isActive", "create", "shutdown", "destroy"])
        self.domain.isActive.return_value = False
        self.domain.create.return_value = 0
        self.conn.defineXML.return_value = self.domain
        self.info = {
            "format": "qcow2", "virtual-size": 30 * 1024**3,
            "backing-filename": str(self.base),
            "full-backing-filename": str(self.base), "backing-filename-format": "qcow2",
            "format-specific": {"type": "qcow2", "data": {}},
        }
        self.base_info = {"format": "qcow2", "virtual-size": 10 * 1024**3,
                          "format-specific": {"type": "qcow2", "data": {}}}
        self.commands = []
        self.process = self.enterContext(patch.object(subprocess, "run", side_effect=self.qemu))
        self.enterContext(patch("shutil.which", side_effect=lambda name: "/usr/bin/" + name))
        self.manager = None

    def tearDown(self):
        if self.manager is not None:
            self.manager.close()

    def write_config(self):
        lines = []
        for section, settings in self.config.items():
            lines.append(f"[{section}]")
            lines.extend(f"{key} = {json.dumps(value)}" for key, value in settings.items())
        self.path.write_text("\n".join(lines), encoding="utf-8")

    def qemu(self, command, **kwargs):
        self.commands.append(command)
        self.assertEqual(Path(command[0]).name, "qemu-img")
        if command[1] == "info":
            data = self.base_info if command[-1] == str(self.base) else self.info
            return subprocess.CompletedProcess(command, 0, json.dumps(data), "")
        if command[1] == "check":
            return subprocess.CompletedProcess(command, 0, "{}", "")
        self.assertEqual(command[1], "create")
        target = Path(command[-2])
        self.assertTrue(target.is_relative_to(self.root), "writes must remain in fixture")
        target.write_bytes(b"fixture overlay")
        return subprocess.CompletedProcess(command, 0, "", "")

    def make_manager(self):
        self.manager = self.vm.ProjectVMManager(self.path)
        return self.manager

    def existing(self):
        manager = self.make_manager()
        self.storage.mkdir()
        self.overlay.write_bytes(b"fixture overlay")
        self.conn.lookupByName.side_effect = None
        self.conn.lookupByName.return_value = self.domain
        self.domain.XMLDesc.return_value = manager._generate_domain_xml(str(self.overlay))
        return manager

    def normalized_domain_root(self):
        fixture = Path(__file__).parent / "fixtures" / "fedora_q35_libvirt_normalized.xml"
        root = ET.parse(fixture).getroot()
        root.find("name").text = self.config["vm"]["name"]
        root.find("devices/emulator").text = "/usr/bin/qemu-system-x86_64"
        root.find("devices/disk/source").set("file", str(self.overlay))
        root.find("devices/disk/backingStore/source").set("file", str(self.base))
        return root

    def test_fedora_libvirt_normalized_q35_xml_is_accepted(self):
        manager = self.existing()
        root = self.normalized_domain_root()
        xml = ET.tostring(root, encoding="unicode")
        manager._validate_domain_xml(xml)
        self.domain.XMLDesc.return_value = xml
        manager.start_vm()
        self.domain.create.assert_called_once_with()
        root.find("os/type").set("machine", "pc-q35-9.2")
        manager._validate_domain_xml(ET.tostring(root, encoding="unicode"))

    def test_fedora_libvirt_normalized_q35_unsafe_mutations_are_rejected(self):
        manager = self.make_manager()
        mutations = {
            "network interface": lambda r: ET.SubElement(r.find("devices"), "interface", type="network"),
            "host device": lambda r: ET.SubElement(r.find("devices"), "hostdev", mode="subsystem"),
            "host audio": lambda r: r.find("devices/audio").set("type", "alsa"),
            "USB mouse": lambda r: r.find("devices/input[@type='mouse']").set("bus", "usb"),
            "unexpected input type": lambda r: r.find("devices/input[@type='keyboard']").set("type", "tablet"),
            "watchdog model": lambda r: r.find("devices/watchdog").set("model", "ib700"),
            "watchdog action": lambda r: r.find("devices/watchdog").set("action", "poweroff"),
            "non-Q35 machine": lambda r: r.find("os/type").set("machine", "pc-i440fx-10.2"),
            "invalid Q35 version": lambda r: r.find("os/type").set("machine", "pc-q35-unsafe"),
            "CPU mode": lambda r: r.find("cpu").set("mode", "host-model"),
            "CD boot": lambda r: r.find("os/boot").set("dev", "cdrom"),
            "graphics": lambda r: ET.SubElement(r.find("devices"), "graphics", type="vnc"),
            "extra channel": lambda r: ET.SubElement(r.find("devices"), "channel", type="unix"),
            "extra disk": lambda r: ET.SubElement(r.find("devices"), "disk", type="file"),
            "QEMU extension": lambda r: ET.SubElement(
                r, "{http://libvirt.org/schemas/domain/qemu/1.0}commandline"
            ),
        }
        for name, mutate in mutations.items():
            with self.subTest(name=name):
                root = self.normalized_domain_root()
                mutate(root)
                with self.assertRaises(self.vm.UnsafeDomainError):
                    manager._validate_domain_xml(ET.tostring(root, encoding="unicode"))

    def test_failed_preflight_blocks_creation(self):
        self.preflight.side_effect = preflight.ResourceError("not enough RAM")
        with self.assertRaises(preflight.PreflightError):
            self.make_manager().create_and_define_vm()
        self.assertFalse(self.storage.exists())
        self.conn.defineXML.assert_not_called()
        self.process.assert_not_called()

    def test_failed_preflight_blocks_direct_disk_creation(self):
        self.preflight.side_effect = preflight.ResourceError("not enough RAM")
        with self.assertRaises(preflight.PreflightError):
            self.make_manager().create_disk_image()
        self.assertFalse(self.storage.exists())
        self.process.assert_not_called()

    def test_failed_preflight_blocks_start(self):
        manager = self.existing()
        self.preflight.side_effect = preflight.ResourceError("not enough RAM")
        with self.assertRaises(preflight.PreflightError):
            manager.start_vm()
        self.domain.create.assert_not_called()

    def test_creation_reuses_shared_preflight_and_config(self):
        manager = self.make_manager()
        self.assertIs(manager.create_and_define_vm(), self.domain)
        self.preflight.assert_called()
        self.assertEqual(self.preflight.call_args.kwargs["config"], self.config)
        self.connect.assert_called_once_with(uri="qemu:///system")
        self.assertTrue(self.overlay.exists())

    def test_lookup_missing_domain_returns_none(self):
        self.assertIsNone(self.make_manager().get_domain())

    def test_lookup_other_failure_is_not_missing(self):
        self.conn.lookupByName.side_effect = LibvirtError("permission denied", 29)
        with self.assertRaises((RuntimeError, preflight.PreflightError)):
            self.make_manager().create_and_define_vm()
        self.conn.defineXML.assert_not_called()
        self.assertFalse(self.storage.exists())

    def test_matching_name_with_network_is_rejected_for_creation(self):
        manager = self.existing()
        root = ET.fromstring(self.domain.XMLDesc.return_value)
        ET.SubElement(root.find("devices"), "interface", type="network")
        self.domain.XMLDesc.return_value = ET.tostring(root, encoding="unicode")
        with self.assertRaises((RuntimeError, preflight.PreflightError)):
            manager.create_and_define_vm()
        self.conn.defineXML.assert_not_called()

    def test_matching_name_with_network_is_rejected_for_start(self):
        manager = self.existing()
        root = ET.fromstring(self.domain.XMLDesc.return_value)
        ET.SubElement(root.find("devices"), "interface", type="bridge")
        self.domain.XMLDesc.return_value = ET.tostring(root, encoding="unicode")
        with self.assertRaises((RuntimeError, preflight.PreflightError)):
            manager.start_vm()
        self.domain.create.assert_not_called()

    def test_existing_domain_other_disk_is_rejected(self):
        manager = self.existing()
        root = ET.fromstring(self.domain.XMLDesc.return_value)
        root.find("devices/disk/source").set("file", "/unrelated/other.qcow2")
        self.domain.XMLDesc.return_value = ET.tostring(root, encoding="unicode")
        with self.assertRaises((RuntimeError, preflight.PreflightError)):
            manager.start_vm()
        self.domain.create.assert_not_called()

    def test_existing_qemu_commandline_is_rejected(self):
        manager = self.existing()
        root = ET.fromstring(self.domain.XMLDesc.return_value)
        cmd = ET.SubElement(root, "{http://libvirt.org/schemas/domain/qemu/1.0}commandline")
        ET.SubElement(cmd, "{http://libvirt.org/schemas/domain/qemu/1.0}arg", value="-net")
        self.domain.XMLDesc.return_value = ET.tostring(root, encoding="unicode")
        with self.assertRaises((RuntimeError, preflight.PreflightError)):
            manager.start_vm()
        self.domain.create.assert_not_called()

    def test_malformed_existing_xml_is_rejected(self):
        manager = self.existing()
        self.domain.XMLDesc.return_value = "not XML"
        with self.assertRaises((RuntimeError, preflight.PreflightError)):
            manager.start_vm()
        self.domain.create.assert_not_called()

    def test_existing_domain_is_validated_without_redefinition(self):
        manager = self.existing()
        self.assertIs(manager.create_and_define_vm(), self.domain)
        self.domain.XMLDesc.assert_called()
        self.conn.defineXML.assert_not_called()
        self.assertTrue(any(c[1] == "info" for c in self.commands))

    def test_start_checks_inactive_definition_even_when_live_xml_looks_safe(self):
        manager = self.existing()
        safe = self.domain.XMLDesc.return_value
        root = ET.fromstring(safe)
        ET.SubElement(root.find("devices"), "hostdev", type="pci")
        unsafe = ET.tostring(root, encoding="unicode")
        self.domain.XMLDesc.side_effect = lambda flags=0: unsafe if flags == 2 else safe
        with self.assertRaises((RuntimeError, preflight.PreflightError)):
            manager.start_vm()
        self.domain.create.assert_not_called()

    def test_start_valid_domain(self):
        manager = self.existing()
        manager.start_vm()
        self.domain.create.assert_called_once_with()
        self.preflight.assert_called()
        self.assertIn("[VM ISOLATION] Verified:", self.output.getvalue())
        self.assertIn("0 network interfaces", self.output.getvalue())

    def test_stop_missing_never_creates(self):
        self.make_manager().stop_vm()
        self.process.assert_not_called()
        self.conn.defineXML.assert_not_called()
        self.assertFalse(self.storage.exists())
        self.preflight.assert_not_called()

    def test_stop_active_domain_does_not_require_resources(self):
        manager = self.existing()
        self.domain.isActive.return_value = True
        self.preflight.side_effect = preflight.ResourceError("no memory")
        manager.stop_vm()
        self.domain.shutdown.assert_called_once_with()
        self.process.assert_not_called()

    def test_force_stop_active_domain(self):
        manager = self.existing()
        self.domain.isActive.return_value = True
        manager.stop_vm(force=True)
        self.domain.destroy.assert_called_once_with()
        self.process.assert_not_called()

    def test_existing_wrong_backing_is_rejected_without_overwrite(self):
        manager = self.existing()
        self.info["full-backing-filename"] = "/untrusted/base.qcow2"
        with self.assertRaises((RuntimeError, preflight.PreflightError)):
            manager.create_disk_image()
        self.assertEqual(self.overlay.read_bytes(), b"fixture overlay")

    def test_existing_wrong_format_is_rejected(self):
        manager = self.existing()
        self.info["format"] = "raw"
        with self.assertRaises((RuntimeError, preflight.PreflightError)):
            manager.create_disk_image()

    def test_existing_wrong_capacity_is_rejected(self):
        manager = self.existing()
        self.info["virtual-size"] = 1
        with self.assertRaises((RuntimeError, preflight.PreflightError)):
            manager.create_disk_image()

    def test_existing_external_data_file_is_rejected(self):
        manager = self.existing()
        self.info["format-specific"]["data"]["data-file"] = "/untrusted/data"
        with self.assertRaises((RuntimeError, preflight.PreflightError)):
            manager.create_disk_image()

    def test_existing_corrupt_image_is_rejected(self):
        manager = self.existing()
        def check(command, **kwargs):
            if command[1] == "check":
                raise subprocess.CalledProcessError(2, command, stderr="corrupt")
            return self.qemu(command, **kwargs)
        self.process.side_effect = check
        with self.assertRaises((RuntimeError, preflight.PreflightError)):
            manager.create_disk_image()

    def test_missing_base_is_rejected_before_disk_creation(self):
        self.base.unlink()
        with self.assertRaises((RuntimeError, preflight.PreflightError)):
            self.make_manager().create_disk_image()
        self.assertFalse(self.storage.exists())

    def test_unverified_base_is_rejected(self):
        self.base.with_suffix(".qcow2.sha256").unlink()
        with self.assertRaises((RuntimeError, preflight.PreflightError)):
            self.make_manager().create_disk_image()
        self.assertFalse(self.storage.exists())

    def test_modified_base_is_rejected(self):
        self.base.write_bytes(b"changed after provisioning")
        with self.assertRaises((RuntimeError, preflight.PreflightError)):
            self.make_manager().create_disk_image()
        self.assertFalse(self.storage.exists())

    def test_overlay_symlink_is_rejected(self):
        self.storage.mkdir()
        self.overlay.symlink_to(self.base)
        with self.assertRaises((RuntimeError, preflight.PreflightError)):
            self.make_manager().create_disk_image()

    def test_xml_escapes_storage_path(self):
        xml = self.make_manager()._generate_domain_xml("/images/owner's & guest.qcow2")
        root = ET.fromstring(xml)
        self.assertEqual(root.find("devices/disk/source").get("file"), "/images/owner's & guest.qcow2")
        self.assertEqual(root.findall(".//interface"), [])

    def test_xml_is_kvm_and_headless(self):
        root = ET.fromstring(self.make_manager()._generate_domain_xml(str(self.overlay)))
        self.assertEqual(root.get("type"), "kvm")
        self.assertEqual(root.findtext("memory"), "2097152")
        self.assertEqual(root.findtext("vcpu"), "2")
        self.assertIsNone(root.find(".//graphics"))
        self.assertIsNone(root.find(".//interface"))

    def test_name_cannot_escape_storage_directory(self):
        self.config["vm"]["name"] = "../../escape"
        self.write_config()
        with self.assertRaises(preflight.ConfigurationError):
            self.make_manager()

    def test_relative_base_path_is_rejected(self):
        self.config["vm"]["base_image_path"] = "relative.qcow2"
        self.write_config()
        with self.assertRaises(preflight.ConfigurationError):
            self.make_manager()

    def test_close_is_idempotent(self):
        manager = self.make_manager()
        manager.get_domain()
        manager.close()
        manager.close()
        self.conn.close.assert_called_once_with()
        self.manager = None

    def test_domain_state_query_error_is_classified(self):
        manager = self.existing()
        self.domain.isActive.side_effect = LibvirtError("connection lost")
        with self.assertRaises(self.vm.VMError) as caught:
            manager.create_and_define_vm()
        self.assertIs(caught.exception.__cause__, self.domain.isActive.side_effect)

    def test_xml_cannot_disable_the_verified_backing_chain(self):
        manager = self.existing()
        root = ET.fromstring(self.domain.XMLDesc.return_value)
        ET.SubElement(root.find("devices/disk"), "backingStore")
        self.domain.XMLDesc.return_value = ET.tostring(root, encoding="unicode")
        with self.assertRaises(self.vm.UnsafeDomainError):
            manager.start_vm()
        self.domain.create.assert_not_called()

    def test_import_does_not_require_libvirt(self):
        spec = importlib.util.spec_from_file_location("containment.host.vm_import_test", self.vm.__file__)
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"libvirt": None}):
            spec.loader.exec_module(module)
        self.assertTrue(callable(module.ProjectVMManager))

    def test_missing_vm_specific_settings_are_configuration_errors(self):
        for key in ("vcpus", "base_image_path"):
            with self.subTest(key=key):
                config = copy.deepcopy(self.config)
                del config["vm"][key]
                with patch.object(preflight, "load_vm_config", return_value=config):
                    with self.assertRaises(preflight.ConfigurationError):
                        self.make_manager()

    def test_base_and_overlay_cannot_be_the_same_path(self):
        self.config["vm"]["base_image_path"] = str(self.overlay)
        self.write_config()
        with self.assertRaises(preflight.ConfigurationError):
            self.make_manager()

    def test_valid_existing_overlay_is_checked_without_recreation(self):
        manager = self.existing()
        self.assertEqual(manager.create_disk_image(), str(self.overlay))
        self.assertEqual(self.overlay.read_bytes(), b"fixture overlay")
        self.assertFalse(any(c[1] == "create" for c in self.commands))
        self.assertEqual(sum(c[1] == "check" for c in self.commands), 2)

    def test_relative_backing_resolves_to_expected_base(self):
        manager = self.existing()
        self.info["backing-filename"] = "../base.qcow2"
        self.assertEqual(manager.create_disk_image(), str(self.overlay))

    def test_image_metadata_rejects_unexpected_dependencies(self):
        manager = self.existing()
        valid = copy.deepcopy(self.info)
        for change in ({"encrypted": True}, {"snapshots": [{"id": "1"}]},
                       {"backing-filename": None},
                       {"format-specific": {"data": [{"data-file": "/other"}]}}):
            with self.subTest(change=change):
                self.info = valid | change
                with self.assertRaises(self.vm.ImageValidationError):
                    manager.create_disk_image()

    def test_base_with_backing_chain_is_rejected(self):
        self.base_info["backing-filename"] = "/untrusted/parent"
        with self.assertRaises(self.vm.ImageValidationError):
            self.make_manager().create_disk_image()
        self.assertFalse(self.storage.exists())

    def test_malformed_qemu_json_is_classified(self):
        self.process.return_value = subprocess.CompletedProcess([], 0, "not JSON", "")
        self.process.side_effect = None
        with self.assertRaises(self.vm.ImageValidationError) as caught:
            self.make_manager().create_disk_image()
        self.assertIsInstance(caught.exception.__cause__, ValueError)

    def test_missing_qemu_img_is_dependency_error(self):
        with patch("shutil.which", return_value=None):
            with self.assertRaises(preflight.DependencyError):
                self.make_manager().create_disk_image()
        self.process.assert_not_called()

    def test_qemu_timeout_prevents_definition(self):
        self.process.side_effect = subprocess.TimeoutExpired("qemu-img", 120)
        with self.assertRaises(self.vm.ImageValidationError) as caught:
            self.make_manager().create_and_define_vm()
        self.assertIs(caught.exception.__cause__, self.process.side_effect)
        self.conn.defineXML.assert_not_called()

    def test_unreadable_checksum_receipt_is_classified(self):
        Path(str(self.base) + ".sha256").write_bytes(b"\xff")
        with self.assertRaises(self.vm.ImageValidationError):
            self.make_manager().create_disk_image()

    def test_failed_creation_removes_only_its_staging_files(self):
        def fail_create(command, **kwargs):
            result = self.qemu(command, **kwargs)
            if command[1] == "create":
                raise subprocess.CalledProcessError(1, command)
            return result
        self.process.side_effect = fail_create
        with self.assertRaises(self.vm.ImageValidationError):
            self.make_manager().create_disk_image()
        self.assertFalse(self.overlay.exists())
        self.assertEqual(list(self.storage.iterdir()), [])

    def test_publication_race_never_overwrites_another_disk(self):
        def collision(source, destination):
            Path(destination).write_bytes(b"another writer's disk")
            raise FileExistsError("target appeared during creation")
        with patch.object(self.vm.os, "link", side_effect=collision):
            with self.assertRaises(self.vm.ImageValidationError):
                self.make_manager().create_disk_image()
        self.assertEqual(self.overlay.read_bytes(), b"another writer's disk")
        self.assertEqual(list(self.storage.iterdir()), [self.overlay])

    def test_domain_configuration_mismatches_block_start(self):
        manager = self.existing()
        safe = self.domain.XMLDesc.return_value
        mutations = {
            "software emulation": lambda r: r.set("type", "qemu"),
            "memory": lambda r: setattr(r.find("memory"), "text", "1"),
            "memory units": lambda r: r.find("memory").set("unit", "GiB"),
            "architecture": lambda r: r.find("os/type").set("arch", "aarch64"),
            "emulator": lambda r: setattr(r.find("devices/emulator"), "text", "/other/qemu"),
            "extra disk": lambda r: ET.SubElement(r.find("devices"), "disk"),
            "console TCP": lambda r: r.find("devices/console").set("type", "tcp"),
            "RNG backend": lambda r: r.find("devices/rng/backend").set("model", "egd"),
        }
        for name, mutate in mutations.items():
            with self.subTest(name=name):
                root = ET.fromstring(safe)
                mutate(root)
                self.domain.XMLDesc.return_value = ET.tostring(root, encoding="unicode")
                with self.assertRaises(self.vm.UnsafeDomainError):
                    manager.start_vm()
        self.domain.create.assert_not_called()

    def test_libvirt_enriched_xml_with_verified_backing_is_accepted(self):
        manager = self.existing()
        root = ET.fromstring(self.domain.XMLDesc.return_value)
        ET.SubElement(root, "uuid").text = "00000000-0000-0000-0000-000000000001"
        store = ET.SubElement(root.find("devices/disk"), "backingStore", type="file", index="1")
        ET.SubElement(store, "format", type="qcow2")
        ET.SubElement(store, "source", file=str(self.base))
        ET.SubElement(store, "backingStore")
        ET.SubElement(root.find("devices"), "memballoon", model="virtio")
        self.domain.XMLDesc.return_value = ET.tostring(root, encoding="unicode")
        manager.start_vm()
        self.domain.create.assert_called_once_with()

    def test_domain_xml_query_error_prevents_start(self):
        manager = self.existing()
        self.domain.XMLDesc.side_effect = LibvirtError("query denied", 29)
        with self.assertRaises(self.vm.VMError) as caught:
            manager.start_vm()
        self.assertIs(caught.exception.__cause__, self.domain.XMLDesc.side_effect)
        self.domain.create.assert_not_called()

    def test_define_failure_closes_context_connection(self):
        manager = self.make_manager()
        self.conn.defineXML.side_effect = LibvirtError("definition denied", 29)
        with self.assertRaises(self.vm.VMError):
            with manager:
                manager.create_and_define_vm()
        self.conn.close.assert_called_once_with()
        self.assertTrue(self.overlay.exists(), "retain validated disk for explicit review/retry")

    def test_null_definition_is_failure(self):
        self.conn.defineXML.return_value = None
        with self.assertRaises(self.vm.VMError):
            self.make_manager().create_and_define_vm()

    def test_start_missing_does_not_create(self):
        with self.assertRaises(self.vm.VMError):
            self.make_manager().start_vm()
        self.conn.defineXML.assert_not_called()
        self.process.assert_not_called()

    def test_already_active_domain_is_not_restarted_or_inspected_offline(self):
        manager = self.existing()
        self.domain.isActive.return_value = True
        manager.start_vm()
        self.assertIs(manager.create_and_define_vm(), self.domain)
        self.domain.create.assert_not_called()
        self.process.assert_not_called()
        self.domain.XMLDesc.assert_called()

    def test_lifecycle_errors_retain_cause(self):
        manager = self.existing()
        self.domain.create.side_effect = LibvirtError("start denied", 29)
        with self.assertRaises(self.vm.VMError) as caught:
            manager.start_vm()
        self.assertIs(caught.exception.__cause__, self.domain.create.side_effect)
        self.domain.isActive.return_value = True
        self.domain.shutdown.side_effect = LibvirtError("shutdown denied", 29)
        with self.assertRaises(self.vm.VMError) as caught:
            manager.stop_vm()
        self.assertIs(caught.exception.__cause__, self.domain.shutdown.side_effect)

    def test_cleanup_preserves_primary_failure(self):
        manager = self.make_manager()
        manager.get_domain()
        self.conn.close.side_effect = LibvirtError("close failed")
        original = self.vm.VMError("primary")
        with self.assertRaises(self.vm.VMError) as caught:
            with manager:
                raise original
        self.assertIs(caught.exception, original)
        self.assertIn("close failed", original.__notes__[0])

    def test_cleanup_failure_on_success_is_reported(self):
        manager = self.make_manager()
        self.conn.close.side_effect = LibvirtError("close failed")
        with self.assertRaises(self.vm.VMError):
            with manager:
                manager.get_domain()

    def test_cli_start_creates_then_validates_and_starts(self):
        manager = self.make_manager()
        self.domain.XMLDesc.return_value = manager._generate_domain_xml(str(self.overlay))
        self.conn.lookupByName.side_effect = [LibvirtError("missing", 42), self.domain]
        self.assertEqual(self.vm.main(["start", "--config", str(self.path)]), 0)
        self.conn.defineXML.assert_called_once()
        self.domain.create.assert_called_once_with()
        self.conn.close.assert_called_once_with()

    def test_cli_failure_prints_message_and_closes_connection(self):
        self.conn.defineXML.side_effect = LibvirtError("definition denied", 29)
        self.conn.close.side_effect = LibvirtError("close failed")
        with redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(self.vm.main(["create", "--config", str(self.path)]), 1)
        self.assertIn("definition denied", errors.getvalue())
        self.assertIn("close failed", errors.getvalue())
        self.domain.create.assert_not_called()

    def test_invalid_cli_action_has_no_side_effects(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
            self.vm.main(["unexpected"])
        self.assertEqual(caught.exception.code, 2)
        self.preflight.assert_not_called()
        self.connect.assert_not_called()

    def run_cli(self, action):
        original_open = open
        def config_open(path, *args, **kwargs):
            if str(path).endswith("vm.toml"):
                path = self.path
            return original_open(path, *args, **kwargs)
        # Guard *all* mutation boundaries, including the original buggy CLI path.
        with patch("builtins.open", side_effect=config_open), \
             patch.object(Path, "mkdir") as mkdir, \
             patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "{}", "")) as process, \
             patch.object(sys, "argv", [str(self.vm.__file__), action, "--config", str(self.path)]):
            try:
                runpy.run_path(self.vm.__file__, run_name="__main__")
            except SystemExit as e:
                self.assertEqual(e.code, 0)
        return mkdir, process

    def test_stop_cli_never_creates_a_missing_domain_or_disk(self):
        mkdir, process = self.run_cli("stop")
        mkdir.assert_not_called()
        process.assert_not_called()
        self.conn.defineXML.assert_not_called()

    def test_force_stop_cli_never_creates_a_missing_domain_or_disk(self):
        mkdir, process = self.run_cli("force-stop")
        mkdir.assert_not_called()
        process.assert_not_called()
        self.conn.defineXML.assert_not_called()

    def test_default_mode_is_experiment(self):
        manager = self.make_manager()
        self.assertEqual(manager.mode, self.vm.MODE_EXPERIMENT)

    def test_invalid_mode_raises_configuration_error(self):
        with self.assertRaises(preflight.ConfigurationError):
            self.vm.ProjectVMManager(self.path, mode="invalid_mode")

    def test_provisioning_mode_generates_isolated_nat_interface(self):
        manager = self.vm.ProjectVMManager(self.path, mode=self.vm.MODE_PROVISIONING)
        xml = manager._generate_domain_xml(str(self.overlay))
        root = ET.fromstring(xml)
        interfaces = root.findall(".//interface")
        self.assertEqual(len(interfaces), 1)
        self.assertEqual(interfaces[0].get("type"), "network")
        self.assertEqual(interfaces[0].find("source").get("network"), "default")
        self.assertEqual(interfaces[0].find("model").get("type"), "virtio")

    def test_provisioning_mode_accepts_valid_provisioning_xml(self):
        manager = self.vm.ProjectVMManager(self.path, mode=self.vm.MODE_PROVISIONING)
        xml = manager._generate_domain_xml(str(self.overlay))
        # Should validate without raising
        manager._validate_domain_xml(xml)

    def test_experiment_mode_rejects_provisioning_xml(self):
        prov_manager = self.vm.ProjectVMManager(self.path, mode=self.vm.MODE_PROVISIONING)
        prov_xml = prov_manager._generate_domain_xml(str(self.overlay))
        exp_manager = self.vm.ProjectVMManager(self.path, mode=self.vm.MODE_EXPERIMENT)
        with self.assertRaises(self.vm.UnsafeDomainError):
            exp_manager._validate_domain_xml(prov_xml)

    def test_provisioning_mode_rejects_multiple_interfaces(self):
        manager = self.vm.ProjectVMManager(self.path, mode=self.vm.MODE_PROVISIONING)
        xml = manager._generate_domain_xml(str(self.overlay))
        root = ET.fromstring(xml)
        ET.SubElement(root.find("devices"), "interface", type="network")
        with self.assertRaises(self.vm.UnsafeDomainError):
            manager._validate_domain_xml(ET.tostring(root, encoding="unicode"))

    def test_provisioning_mode_rejects_bridge_interface(self):
        manager = self.vm.ProjectVMManager(self.path, mode=self.vm.MODE_PROVISIONING)
        xml = manager._generate_domain_xml(str(self.overlay))
        root = ET.fromstring(xml)
        iface = root.find("devices/interface")
        iface.set("type", "bridge")
        with self.assertRaises(self.vm.UnsafeDomainError):
            manager._validate_domain_xml(ET.tostring(root, encoding="unicode"))

    def test_set_mode_experiment_redefines_domain_without_nic(self):
        manager = self.existing()
        manager.mode = self.vm.MODE_PROVISIONING
        self.domain.isActive.return_value = False
        manager.set_mode(self.vm.MODE_EXPERIMENT)
        self.assertEqual(manager.mode, self.vm.MODE_EXPERIMENT)
        self.conn.defineXML.assert_called()
        defined_xml = self.conn.defineXML.call_args[0][0]
        root = ET.fromstring(defined_xml)
        self.assertEqual(root.findall(".//interface"), [])

    def test_detach_provisioning_nic_transitions_to_experiment_mode(self):
        manager = self.existing()
        manager.mode = self.vm.MODE_PROVISIONING
        self.domain.isActive.return_value = False
        manager.detach_provisioning_nic()
        self.assertEqual(manager.mode, self.vm.MODE_EXPERIMENT)
        self.conn.defineXML.assert_called()

    def test_set_mode_refuses_live_transition_to_experiment(self):
        manager = self.existing()
        manager.mode = self.vm.MODE_PROVISIONING
        self.domain.isActive.return_value = True
        with self.assertRaises(self.vm.VMError) as ctx:
            manager.set_mode(self.vm.MODE_EXPERIMENT)
        self.assertIn("while running", str(ctx.exception))

    def test_status_reports_mode_and_isolation(self):
        manager = self.existing()
        status = manager.status()
        self.assertEqual(status["configured_mode"], self.vm.MODE_EXPERIMENT)
        self.assertTrue(status["isolated"])
        self.assertEqual(status["interfaces"], [])


if __name__ == "__main__":
    unittest.main()
