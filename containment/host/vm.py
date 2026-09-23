import os
import sys
import tomllib
import xml.etree.ElementTree as ET
import libvirt
import subprocess


class ProjectVMManager:
    def __init__(self, config_path):
        with open(config_path, "rb") as f:
            self.config = tomllib.load(f)["vm"]

        self.vm_name = self.config["name"]
        self.memory_kb = self.config["memory_mb"] * 1024
        self.vcpus = self.config["vcpus"]
        self.disk_size_gb = self.config["disk_size_gb"]
        self.base_image = self.config["base_image_path"]
        self.storage_dir = self.config["storage_dir"]

        # Will run this here later
        """
        run_preflight(
            domain_name=self.config["name"],
            storage_path=self.config["storage_dir"],
            uri="qemu:///system",
            min_ram_mb=self.config["memory_mb"],
            min_disk_gb=self.config["disk_size_gb"],
        )
        """

        # will use check_libvirt_connection from preflight when added
        # self.conn = check_libvirt_connection("qemu:///system")
        self.conn = libvirt.open("qemu:///system")
        if not self.conn:
            raise RuntimeError("Failed to open connection to qemu:///system")

    def _get_target_disk_path(self):
        return os.path.join(self.storage_dir, f"{self.vm_name}.qcow2")

    def create_disk_image(self) -> str:
        """Creates a copy-on-write (qcow2) disk image backed by the Fedora base image."""
        os.makedirs(self.storage_dir, exist_ok=True)
        target_path = self._get_target_disk_path()

        if os.path.exists(target_path):
            print(f"Disk image already exists at {target_path}")
            return target_path

        print(f"Creating {self.disk_size_gb}GB disk image at {target_path}...")

        cmd = [
            "qemu-img", "create",
            "-f", "qcow2",
            "-b", self.base_image,
            "-F", "qcow2",
            target_path,
            f"{self.disk_size_gb}G"
        ]

        try:
            subprocess.run(cmd, check=True, capture_output=True, text=True)
        except subprocess.CalledProcessError as e:
            raise RuntimeError(f"Failed to create qcow2 image: {e.stderr.strip()}") from e

        return target_path

    def _generate_domain_xml(self, disk_path: str):
        """
        Generates minimal libvirt Domain XML.
        Key highlights:
        - Headless (Serial console only, graphics disabled)
        - No default NAT network attached (isolated interface setup left for networking items)
        """
        xml = f"""
        <domain type='kvm'>
          <name>{self.vm_name}</name>
          <memory unit='KiB'>{self.memory_kb}</memory>
          <currentMemory unit='KiB'>{self.memory_kb}</currentMemory>
          <vcpu placement='static'>{self.vcpus}</vcpu>
          <os>
            <type arch='x86_64' machine='q35'>hvm</type>
            <boot dev='hd'/>
          </os>
          <features>
            <acpi/>
            <apic/>
          </features>
          <cpu mode='host-passthrough' check='none'/>
          <clock offset='utc'/>
          <on_poweroff>destroy</on_poweroff>
          <on_reboot>restart</on_reboot>
          <on_crash>destroy</on_crash>
          <devices>
            <emulator>/usr/bin/qemu-system-x86_64</emulator>
            
            <!-- Disk Device -->
            <disk type='file' device='disk'>
              <driver name='qemu' type='qcow2'/>
              <source file='{disk_path}'/>
              <target dev='vda' bus='virtio'/>
            </disk>

            <!-- Headless Serial Console Setup -->
            <serial type='pty'>
              <target port='0'/>
            </serial>
            <console type='pty'>
              <target type='serial' port='0'/>
            </console>

            <rng model='virtio'>
              <backend model='random'>/dev/urandom</backend>
            </rng>
          </devices>
        </domain>
        """
        return xml.strip()

    def get_domain(self):
        """Attempts to look up the existing VM domain."""
        # will use check_existing_domain later 
        try:
            return self.conn.lookupByName(self.vm_name)
        except libvirt.libvirtError:
            return None

    def create_and_define_vm(self):
        """Idempotent definition of the project VM."""
        # This is handled in preflight already 
        domain = self.get_domain()
        if domain is not None:
            print(f"Domain '{self.vm_name}' already exists in libvirt. Skipping creation.")
            return domain

        disk_path = self.create_disk_image()
        xml_desc = self._generate_domain_xml(disk_path)

        print(f"Defining VM '{self.vm_name}' with libvirt...")
        domain = self.conn.defineXML(xml_desc)
        if not domain:
            raise RuntimeError("Failed to define libvirt domain from XML.")

        print(f"Domain '{self.vm_name}' defined successfully.")
        return domain

    def start_vm(self):
        domain = self.get_domain()
        if not domain:
            raise RuntimeError(f"Cannot start VM: Domain '{self.vm_name}' does not exist.")

        if domain.isActive():
            print(f"Domain '{self.vm_name}' is already running.")
        else:
            print(f"Starting domain '{self.vm_name}'...")
            domain.create()

    def stop_vm(self, force: bool = False):
        domain = self.get_domain()
        if not domain or not domain.isActive():
            print(f"Domain '{self.vm_name}' is not running.")
            return

        if force:
            print(f"Force stopping (destroying) domain '{self.vm_name}'...")
            domain.destroy()
        else:
            print(f"Requesting graceful shutdown for domain '{self.vm_name}'...")
            domain.shutdown()

    def close(self):
        if self.conn:
            self.conn.close()


if __name__ == "__main__":
    config_file = os.path.join(
        os.path.dirname(__file__), "..", "config", "vm.toml"
    )

    manager = ProjectVMManager(config_file)

    try:
        domain = manager.create_and_define_vm()

        if len(sys.argv) > 1:
            action = sys.argv[1].lower()
            if action == "start":
                manager.start_vm()
            elif action == "stop":
                manager.stop_vm(force=False)
            elif action == "force-stop":
                manager.stop_vm(force=True)
            else:
                print(f"Unknown command: {action}. Options: start, stop, force-stop")
    finally:
        manager.close()