"""Manage the configured headless KVM domain without running an experiment.

Creation and startup require shared host preflight and offline image validation.
Existing domains must match the configured resources and restricted device XML.
These checks do not replace guest/container isolation verification (#10/#14).
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

if __package__:
    from . import preflight
else:  # Preserve direct script execution as well as python -m containment.host.vm.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from containment.host import preflight


class VMError(RuntimeError):
    """A VM operation or inspection failed; the original cause is chained."""


class ImageValidationError(VMError):
    """An image is unverified, inconsistent, or incompatible with configuration."""


class UnsafeDomainError(VMError):
    """An existing domain does not match the project's restricted definition."""


MODE_EXPERIMENT = "experiment"
MODE_PROVISIONING = "provisioning"
VALID_MODES = (MODE_EXPERIMENT, MODE_PROVISIONING)


class ProjectVMManager:
    """Own a lazily opened libvirt connection for one configured VM.

    Constructing the manager reads configuration only. Use it as a context
    manager, or call close() when finished. No host checks are bypassed by
    invoking create_disk_image(), create_and_define_vm(), or start_vm() directly.
    """

    def __init__(self, config_path=preflight.DEFAULT_CONFIG_PATH, mode=None):
        self.settings = preflight.load_vm_config(config_path)
        self.config = self.settings["vm"]
        self.vm_name = self.config["name"]
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", self.vm_name):
            raise preflight.ConfigurationError("VM name must be a simple filename-safe identifier.")
        for key in ("vcpus", "base_image_path"):
            if key not in self.config:
                raise preflight.ConfigurationError(f"VM management requires 'vm.{key}'.")
        self.memory_kb = self.config["memory_mb"] * 1024
        self.vcpus = self.config["vcpus"]
        self.disk_size_gb = self.config["disk_size_gb"]
        self.base_image = self.config["base_image_path"]
        self.storage_dir = self.config["storage_dir"]
        if not Path(self.base_image).is_absolute():
            raise preflight.ConfigurationError("'vm.base_image_path' must be absolute.")
        if Path(self.base_image) == Path(self._get_target_disk_path()):
            raise preflight.ConfigurationError("Base image and overlay must be different files.")
        self.mode = mode if mode is not None else self.config.get("mode", MODE_EXPERIMENT)
        if self.mode not in VALID_MODES:
            raise preflight.ConfigurationError(
                f"Invalid mode '{self.mode}'; must be '{MODE_EXPERIMENT}' or '{MODE_PROVISIONING}'."
            )
        self.provisioning_network = self.config.get("provisioning_network", "default")
        self.uri = "qemu:///system"
        self.conn = None

    def _connection(self):
        if self.conn is None:
            self.conn = preflight.check_libvirt_connection(uri=self.uri)
        return self.conn

    def _preflight(self):
        preflight.run_preflight(config=self.settings, uri=self.uri)

    def _get_target_disk_path(self):
        return str(Path(self.storage_dir) / f"{self.vm_name}.qcow2")

    def _qemu_img(self, *arguments):
        executable = shutil.which("qemu-img")
        if executable is None:
            raise preflight.DependencyError("Required executable 'qemu-img' is not on PATH.")
        try:
            return subprocess.run(
                [executable, *arguments], check=True, capture_output=True,
                text=True, timeout=120,
            ).stdout
        except (OSError, subprocess.SubprocessError) as e:
            raise ImageValidationError(f"qemu-img {arguments[0]} failed: {e}") from e

    @staticmethod
    def _regular_file(path):
        if path.is_symlink() or not path.is_file():
            raise ImageValidationError(f"Expected a regular, nonsymlink image file: {path}")

    def _validate_image(self, path, *, overlay):
        """Inspect one QCOW2 header before checking its structure, without repairs.

        Do not enumerate an untrusted backing chain or use force-share. Verify
        the expected backing path before allowing qemu-img check to inspect it.
        Images in use may fail locking; callers must validate them offline.
        """
        self._regular_file(path)
        try:
            info = json.loads(self._qemu_img("info", "--output=json", "-f", "qcow2", str(path)))
        except (ValueError, TypeError) as e:
            raise ImageValidationError(f"Invalid qemu-img information for '{path}'.") from e
        if not isinstance(info, dict) or info.get("format") != "qcow2":
            raise ImageValidationError(f"Image is not QCOW2: {path}")
        size = info.get("virtual-size")
        required = self.disk_size_gb * 1024**3
        if type(size) is not int or size <= 0 or (size != required if overlay else size > required):
            raise ImageValidationError(f"Unexpected virtual capacity for '{path}': {size}; guest requires {required} bytes.")
        if info.get("encrypted") or info.get("snapshots"):
            raise ImageValidationError(f"Encrypted/snapshot images are not supported: {path}")
        # External data files can hide another host path even with a valid backing file.
        def has_external_data(value):
            if isinstance(value, dict):
                return any(key in ("data-file", "data-file-raw") and bool(item)
                           or has_external_data(item) for key, item in value.items())
            if isinstance(value, list):
                return any(has_external_data(item) for item in value)
            return False
        if has_external_data(info):
            raise ImageValidationError(f"External data files are not allowed: {path}")
        backing = info.get("backing-filename")
        full_backing = info.get("full-backing-filename")
        if overlay:
            if not isinstance(backing, str) or not backing:
                raise ImageValidationError(f"Overlay has no backing image: {path}")
            actual = Path(backing)
            if not actual.is_absolute():
                actual = path.parent / actual
            if (actual.resolve() != Path(self.base_image).resolve()
                    or (full_backing is not None and full_backing != str(Path(self.base_image).resolve()))
                    or info.get("backing-filename-format") != "qcow2"):
                raise ImageValidationError(f"Overlay does not use the configured QCOW2 base: {path}")
        elif backing or full_backing:
            raise ImageValidationError(f"Base image must not have a backing chain: {path}")
        self._qemu_img("check", "--output=json", "-f", "qcow2", str(path))

    def _validate_base_image(self):
        """Require the post-customization SHA256 receipt written by setup_host.sh."""
        base = Path(self.base_image)
        receipt = Path(self.base_image + ".sha256")
        self._regular_file(base)
        self._regular_file(receipt)
        try:
            expected = receipt.read_text(encoding="ascii").strip()
            with base.open("rb") as stream:
                actual = hashlib.file_digest(stream, "sha256").hexdigest()
        except (OSError, UnicodeError) as e:
            raise ImageValidationError(f"Cannot verify base image '{base}': {e}") from e
        if not re.fullmatch(r"[0-9a-fA-F]{64}", expected) or actual != expected.lower():
            raise ImageValidationError(f"Base image checksum mismatch: {base}")
        self._validate_image(base, overlay=False)

    def create_disk_image(self):
        """Preflight, validate the base, and reuse or atomically publish an overlay."""
        self._preflight()
        return self._create_disk_image()

    def _create_disk_image(self):
        self._validate_base_image()
        target = Path(self._get_target_disk_path())
        if os.path.lexists(target):
            self._validate_image(target, overlay=True)
            return str(target)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            # A hard-link publication fails if another process creates the target;
            # qemu-img never receives the public filename for an overwrite.
            with tempfile.TemporaryDirectory(prefix=".overlay-", dir=target.parent) as directory:
                staging = Path(directory) / "disk.qcow2"
                self._qemu_img("create", "-f", "qcow2", "-F", "qcow2", "-b",
                               self.base_image, str(staging), f"{self.disk_size_gb}G")
                self._validate_image(staging, overlay=True)
                os.chmod(staging, 0o640)
                os.link(staging, target)
        except OSError as e:
            raise ImageValidationError(f"Cannot publish overlay '{target}': {e}") from e
        return str(target)

    def _generate_domain_xml(self, disk_path: str, uuid: str = None):
        """Generate escaped KVM XML with one disk, PTY console, and zero or one NIC.

        In experiment mode, zero network interfaces are generated.
        In provisioning mode, attaches a single isolated virtio NAT interface.
        """
        emulator = shutil.which("qemu-system-x86_64")
        if emulator is None:
            raise preflight.DependencyError("Required executable 'qemu-system-x86_64' is not on PATH.")
        uuid_element = f"<uuid>{uuid}</uuid>" if uuid else ""
        root = ET.fromstring(f"""<domain type='kvm'>
          <name/>{uuid_element}<memory unit='KiB'/><currentMemory unit='KiB'/>
          <vcpu placement='static'/>
          <os><type arch='x86_64' machine='q35'>hvm</type><boot dev='hd'/></os>
          <features><acpi/><apic/></features>
          <cpu mode='host-passthrough' check='none'/><clock offset='utc'/>
          <on_poweroff>destroy</on_poweroff><on_reboot>restart</on_reboot>
          <on_crash>destroy</on_crash><devices><emulator/>
            <disk type='file' device='disk'><driver name='qemu' type='qcow2'/>
              <source/><target dev='vda' bus='virtio'/></disk>
            <serial type='pty'><target port='0'/></serial>
            <console type='pty'><target type='serial' port='0'/></console>
            <rng model='virtio'><backend model='random'>/dev/urandom</backend></rng>
          </devices></domain>""")
        for tag, value in (("name", self.vm_name), ("memory", self.memory_kb),
                           ("currentMemory", self.memory_kb), ("vcpu", self.vcpus)):
            root.find(tag).text = str(value)
        root.find("devices/emulator").text = emulator
        root.find("devices/disk/source").set("file", disk_path)
        if self.mode == MODE_PROVISIONING:
            devices = root.find("devices")
            iface = ET.SubElement(devices, "interface", type="network")
            ET.SubElement(iface, "source", network=self.provisioning_network)
            ET.SubElement(iface, "model", type="virtio")
        return ET.tostring(root, encoding="unicode")

    def _validate_domain_xml(self, xml, allow_any_mode: bool = False):
        """Reject unknown device channels and mismatched configured resources.

        Libvirt may add UUIDs, addresses, controllers, labels, a balloon,
        PS/2 inputs, disabled audio, and an iTCO watchdog.
        In experiment mode, all network interfaces are strictly prohibited.
        In provisioning mode, exactly one approved virtio NAT NIC is permitted.
        """
        try:
            root = ET.fromstring(xml)
        except (ET.ParseError, TypeError) as e:
            raise UnsafeDomainError("Cannot parse existing domain XML.") from e
        allowed = set("domain name uuid memory currentMemory vcpu os type boot features acpi apic cpu clock timer on_poweroff on_reboot on_crash devices emulator disk driver source target serial console rng backend controller model memballoon input audio watchdog alias address resource partition seclabel label imagelabel baselabel backingStore format".split())
        allowed.update(("interface", "mac", "link"))
        unexpected = sorted({node.tag for node in root.iter() if node.tag not in allowed})
        if unexpected:
            raise UnsafeDomainError(f"Domain contains unexpected XML element(s): {', '.join(unexpected)}.")
        if root.tag != "domain" or root.get("type") != "kvm" or root.findtext("name") != self.vm_name:
            raise UnsafeDomainError("Domain identity or virtualization type differs from configuration.")
        for tag, required in (("memory", self.memory_kb), ("currentMemory", self.memory_kb), ("vcpu", self.vcpus)):
            nodes = root.findall(tag)
            if len(nodes) != 1 or nodes[0].text != str(required):
                raise UnsafeDomainError(f"Domain {tag} differs from configuration.")
            if tag != "vcpu" and nodes[0].get("unit", "KiB") not in ("KiB", "kib"):
                raise UnsafeDomainError("Domain memory units must be KiB.")
        ostypes = root.findall("os/type")
        if len(ostypes) != 1 or ostypes[0].text != "hvm" or ostypes[0].get("arch") != "x86_64":
            raise UnsafeDomainError("Domain architecture differs from configuration.")
        machine = ostypes[0].get("machine", "")
        if machine != "q35" and not re.fullmatch(r"pc-q35-[0-9]+(?:\.[0-9]+)*", machine):
            raise UnsafeDomainError("Domain machine must be Q35.")
        boots = root.findall("os/boot")
        if len(boots) != 1 or boots[0].get("dev") != "hd":
            raise UnsafeDomainError("Domain must boot from the project disk.")
        cpus = root.findall("cpu")
        if len(cpus) != 1 or cpus[0].get("mode") != "host-passthrough":
            raise UnsafeDomainError("Domain CPU mode differs from configuration.")
        devices = root.findall("devices")
        allowed_device_tags = {"emulator", "disk", "serial", "console", "rng", "controller", "memballoon", "input", "audio", "watchdog", "interface"}
        if len(devices) != 1 or any(node.tag not in allowed_device_tags for node in devices[0]):
            raise UnsafeDomainError("Domain contains unexpected devices.")
        interfaces = root.findall(".//interface")
        if not allow_any_mode and self.mode == MODE_EXPERIMENT:
            if interfaces:
                raise UnsafeDomainError(
                    f"Experiment mode prohibits network interfaces, but found {len(interfaces)} attached interface(s). "
                    "Run 'python3 -m containment.host.vm detach-nic' to detach the interface, "
                    "or specify '--mode provisioning' if you intend to run in provisioning mode."
                )
        elif not allow_any_mode and self.mode == MODE_PROVISIONING:
            if len(interfaces) != 1:
                raise UnsafeDomainError(f"Provisioning mode permits exactly one provisioning interface, found {len(interfaces)}.")
            iface = interfaces[0]
            source = iface.find("source")
            model = iface.find("model")
            if (iface.get("type") != "network"
                    or source is None or source.get("network") != self.provisioning_network
                    or model is None or model.get("type") != "virtio"):
                raise UnsafeDomainError("Provisioning interface differs from approved virtio NAT network configuration.")
        else:
            if len(interfaces) > 1:
                raise UnsafeDomainError(f"Domain contains unexpected interface count: {len(interfaces)}.")
            if len(interfaces) == 1:
                iface = interfaces[0]
                source = iface.find("source")
                model = iface.find("model")
                if (iface.get("type") != "network"
                        or source is None or source.get("network") != self.provisioning_network
                        or model is None or model.get("type") != "virtio"):
                    raise UnsafeDomainError("Provisioning interface differs from approved virtio NAT network configuration.")
        inputs = root.findall("devices/input")
        if (len(inputs) > 2
                or len(root.findall(".//input")) != len(inputs)
                or len({(node.get("type"), node.get("bus")) for node in inputs}) != len(inputs)
                or any(set(node.attrib) != {"type", "bus"}
                       or (node.get("type"), node.get("bus")) not in
                       {("mouse", "ps2"), ("keyboard", "ps2")}
                       or any(child.tag not in {"alias", "address"} for child in node)
                       for node in inputs)):
            raise UnsafeDomainError("Domain contains unexpected input devices.")
        audio = root.findall("devices/audio")
        if (len(audio) > 1 or len(root.findall(".//audio")) != len(audio)
                or any(node.get("type") != "none" or set(node.attrib) - {"type", "id"}
                       or len(node) for node in audio)):
            raise UnsafeDomainError("Domain contains unexpected audio devices.")
        watchdogs = root.findall("devices/watchdog")
        if (len(watchdogs) > 1 or len(root.findall(".//watchdog")) != len(watchdogs)
                or any(node.get("model") != "itco" or node.get("action") != "reset"
                       or set(node.attrib) != {"model", "action"}
                       or any(child.tag not in {"alias", "address"} for child in node)
                       for node in watchdogs)):
            raise UnsafeDomainError("Domain contains unexpected watchdog devices.")
        if root.findtext("devices/emulator") != shutil.which("qemu-system-x86_64"):
            raise UnsafeDomainError("Domain emulator differs from the validated executable.")
        disks = root.findall("devices/disk")
        if len(disks) != 1:
            raise UnsafeDomainError("Domain must have exactly one project disk.")
        disk = disks[0]
        source, driver, target = disk.find("source"), disk.find("driver"), disk.find("target")
        if (disk.get("type") != "file" or disk.get("device") != "disk"
                or source is None or source.get("file") != self._get_target_disk_path()
                or set(source.attrib) - {"file", "index"}
                or driver is None or driver.get("type") != "qcow2"
                or target is None or target.get("dev") != "vda" or target.get("bus") != "virtio"):
            raise UnsafeDomainError("Domain disk differs from the configured QCOW2 overlay.")
        for backing in disk.findall("backingStore"):
            if (not len(backing) or backing.get("type") != "file"
                    or backing.find("source") is None
                    or backing.find("source").get("file") != self.base_image
                    or set(backing.find("source").attrib) - {"file", "index"}
                    or backing.find("format") is None or backing.find("format").get("type") != "qcow2"
                    or any(len(child) for child in backing.findall("backingStore"))):
                raise UnsafeDomainError("Domain has an unexpected backing chain.")
        for channel in root.findall("devices/serial") + root.findall("devices/console"):
            if channel.get("type") != "pty":
                raise UnsafeDomainError("Only local PTY consoles are permitted.")
        for backend in root.findall("devices/rng/backend"):
            if backend.get("model") != "random" or backend.text != "/dev/urandom":
                raise UnsafeDomainError("Unexpected RNG backend.")

    def _validate_domain(self, domain, allow_any_mode: bool = False):
        import libvirt
        try:
            # Validate both definitions: a safe live VM can have an unsafe next boot.
            for flags in (0, libvirt.VIR_DOMAIN_XML_INACTIVE):
                self._validate_domain_xml(domain.XMLDesc(flags), allow_any_mode=allow_any_mode)
        except libvirt.libvirtError as e:
            raise VMError(f"Cannot inspect domain '{self.vm_name}': {e}") from e

    def get_domain(self):
        """Return the named domain, or None only for VIR_ERR_NO_DOMAIN."""
        conn = self._connection()
        import libvirt
        try:
            return conn.lookupByName(self.vm_name)
        except libvirt.libvirtError as e:
            if e.get_error_code() == libvirt.VIR_ERR_NO_DOMAIN:
                return None
            raise VMError(f"Cannot look up domain '{self.vm_name}': {e}") from e

    def create_and_define_vm(self):
        """Preflight and validate before reusing a domain or defining a new one."""
        self._preflight()
        domain = self.get_domain()
        if domain is not None:
            import libvirt
            try:
                active = domain.isActive()
            except libvirt.libvirtError as e:
                raise VMError(f"Cannot inspect domain state '{self.vm_name}': {e}") from e

            # If existing domain is shut off and in experiment mode, but caller requested
            # provisioning mode, synchronize the domain to provisioning mode.
            if self.mode == MODE_PROVISIONING and not active:
                try:
                    self._validate_domain(domain)
                except UnsafeDomainError:
                    self.set_mode(MODE_PROVISIONING)
                    domain = self.get_domain()

            self._validate_domain(domain)
            if not active:
                self._create_disk_image()
            return domain
        disk_path = self._create_disk_image()
        xml = self._generate_domain_xml(disk_path)
        self._validate_domain_xml(xml)
        import libvirt
        try:
            domain = self.conn.defineXML(xml)
        except libvirt.libvirtError as e:
            raise VMError(f"Cannot define domain '{self.vm_name}': {e}") from e
        if domain is None:
            raise VMError("Libvirt returned no domain after definition.")
        return domain

    def start_vm(self):
        """Validate the domain and offline disk before starting; never create it."""
        self._preflight()
        domain = self.get_domain()
        if domain is None:
            raise VMError(f"Cannot start missing domain '{self.vm_name}'.")
        self._validate_domain(domain)
        import libvirt
        try:
            if domain.isActive():
                print(f"Domain '{self.vm_name}' is already running; disk inspection requires it offline.")
                return
            self._validate_base_image()
            self._validate_image(Path(self._get_target_disk_path()), overlay=True)
            domain.create()
        except libvirt.libvirtError as e:
            raise VMError(f"Cannot start domain '{self.vm_name}': {e}") from e

    def stop_vm(self, force: bool = False):
        """Stop an existing matching domain without preflight or disk creation."""
        domain = self.get_domain()
        if domain is None:
            print(f"Domain '{self.vm_name}' does not exist; nothing to stop.")
            return
        self._validate_domain(domain, allow_any_mode=True)
        import libvirt
        try:
            if domain.isActive():
                if force:
                    domain.destroy()
                else:
                    domain.shutdown()
        except libvirt.libvirtError as e:
            raise VMError(f"Cannot stop domain '{self.vm_name}': {e}") from e

    def set_mode(self, mode: str):
        """Set the manager mode and synchronize domain definition if existing."""
        if mode not in VALID_MODES:
            raise preflight.ConfigurationError(
                f"Invalid mode '{mode}'; must be '{MODE_EXPERIMENT}' or '{MODE_PROVISIONING}'."
            )
        self.mode = mode
        domain = self.get_domain()
        if domain is not None:
            try:
                active = domain.isActive()
            except Exception as e:
                raise VMError(f"Cannot inspect domain state '{self.vm_name}': {e}") from e
            if active and self.mode == MODE_EXPERIMENT:
                raise VMError(
                    f"Cannot switch domain '{self.vm_name}' to experiment mode while running. "
                    "Stop the domain before detaching the provisioning interface."
                )
            target = self._get_target_disk_path()
            if not os.path.lexists(target):
                self._create_disk_image()
            try:
                uuid = domain.UUIDString()
            except Exception:
                uuid = None
            xml = self._generate_domain_xml(target, uuid=uuid)
            self._validate_domain_xml(xml)
            try:
                domain = self.conn.defineXML(xml)
            except Exception as e:
                raise VMError(f"Failed to redefine domain '{self.vm_name}' in {self.mode} mode: {e}") from e
            if domain is None:
                raise VMError(f"Failed to redefine domain '{self.vm_name}' in {self.mode} mode.")
            self._validate_domain(domain)
        return self.mode

    def detach_provisioning_nic(self):
        """Detach the provisioning interface and enter verified experiment mode."""
        return self.set_mode(MODE_EXPERIMENT)

    def status(self):
        """Return the domain, mode, and network isolation status."""
        domain = self.get_domain()
        disk_path = Path(self._get_target_disk_path())
        result = {
            "vm_name": self.vm_name,
            "configured_mode": self.mode,
            "domain_defined": domain is not None,
            "disk_exists": disk_path.is_file(),
            "is_active": False,
            "interfaces": [],
            "isolated": False,
        }
        if domain is not None:
            try:
                result["is_active"] = domain.isActive()
                xml = domain.XMLDesc(0)
                root = ET.fromstring(xml)
                interfaces = []
                for iface in root.findall(".//interface"):
                    source = iface.find("source")
                    model = iface.find("model")
                    interfaces.append({
                        "type": iface.get("type"),
                        "network": source.get("network") if source is not None else None,
                        "model": model.get("type") if model is not None else None,
                    })
                result["interfaces"] = interfaces
                result["isolated"] = len(interfaces) == 0
            except Exception as e:
                raise VMError(f"Cannot inspect domain status '{self.vm_name}': {e}") from e
        return result

    def close(self):
        """Release the owned connection once; repeated calls do nothing."""
        conn, self.conn = self.conn, None
        if conn is not None:
            try:
                conn.close()
            except Exception as e:
                raise VMError(f"Cannot close libvirt connection: {e}") from e

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        try:
            self.close()
        except VMError as close_error:
            if exc is None:
                raise
            exc.add_note(str(close_error))
        return False


def main(argv=None):
    """Dispatch before mutation; stop commands never take the creation path."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", nargs="?", default="create",
                        choices=("create", "start", "stop", "force-stop", "detach-nic", "set-mode", "status"))
    parser.add_argument("--mode", choices=VALID_MODES, default=None,
                        help="Operating mode: 'experiment' (default, isolated) or 'provisioning'")
    parser.add_argument("--config", type=Path, default=preflight.DEFAULT_CONFIG_PATH)
    parser.add_argument("target_mode", nargs="?", choices=VALID_MODES, default=None,
                        help="Target mode for 'set-mode' action")
    args = parser.parse_args(argv)
    try:
        with ProjectVMManager(args.config, mode=args.mode) as manager:
            if args.action in ("create", "start"):
                manager.create_and_define_vm()
                if args.action == "start":
                    manager.start_vm()
            elif args.action == "stop":
                manager.stop_vm(force=False)
            elif args.action == "force-stop":
                manager.stop_vm(force=True)
            elif args.action == "detach-nic":
                manager.detach_provisioning_nic()
                print(f"[VM OK] Detached provisioning NIC; '{manager.vm_name}' is in experiment mode.")
            elif args.action == "set-mode":
                target = args.target_mode or args.mode or MODE_EXPERIMENT
                manager.set_mode(target)
                print(f"[VM OK] Domain '{manager.vm_name}' set to {target} mode.")
            elif args.action == "status":
                status = manager.status()
                print(f"[VM STATUS] {json.dumps(status, indent=2)}")
    except (preflight.PreflightError, VMError) as e:
        print(f"[VM FAIL] {e}", file=sys.stderr)
        for note in getattr(e, "__notes__", ()):
            print(note, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
