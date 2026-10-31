"""Unit tests for VM network isolation and fail-closed startup verification."""

import unittest
from xml.etree import ElementTree as ET

from containment.host.isolation import (
    MODE_EXPERIMENT,
    MODE_PROVISIONING,
    IsolationError,
    audit_domain_interfaces,
    format_isolation_summary,
    verify_domain_isolation,
)


class NetworkIsolationTests(unittest.TestCase):
    """Test libvirt domain network interface auditing and fail-closed isolation checks."""

    def make_domain_xml(self, devices_body: str = "") -> str:
        """Create a minimal well-formed libvirt domain XML for testing."""
        return (
            "<domain type='kvm'>\n"
            "  <name>fedora-server</name>\n"
            "  <memory unit='KiB'>4194304</memory>\n"
            "  <vcpu placement='static'>2</vcpu>\n"
            "  <os><type arch='x86_64' machine='pc-q35-10.2'>hvm</type></os>\n"
            "  <devices>\n"
            "    <emulator>/usr/bin/qemu-system-x86_64</emulator>\n"
            "    <disk type='file' device='disk'><driver name='qemu' type='qcow2'/><target dev='vda'/></disk>\n"
            f"    {devices_body}\n"
            "  </devices>\n"
            "</domain>"
        )

    # -------------------------------------------------------------------------
    # Experiment Mode Tests (Strict Isolation: 0 NICs required)
    # -------------------------------------------------------------------------

    def test_isolated_domain_passes_experiment_mode(self):
        """Experiment mode succeeds when 0 network interfaces are attached."""
        xml = self.make_domain_xml()
        report = verify_domain_isolation(xml, mode=MODE_EXPERIMENT)
        self.assertTrue(report["isolated"])
        self.assertEqual(report["mode"], MODE_EXPERIMENT)
        self.assertEqual(report["interface_count"], 0)
        self.assertEqual(report["interfaces"], [])
        self.assertIn("fully isolated", report["summary"])

    def test_experiment_mode_rejects_nat_interface(self):
        """Experiment mode must reject libvirt NAT (network) interfaces."""
        iface = (
            "<interface type='network'>\n"
            "  <source network='default'/>\n"
            "  <model type='virtio'/>\n"
            "  <mac address='52:54:00:11:22:33'/>\n"
            "</interface>"
        )
        xml = self.make_domain_xml(iface)
        with self.assertRaises(IsolationError) as ctx:
            verify_domain_isolation(xml, mode=MODE_EXPERIMENT)
        self.assertIn("strictly prohibits network interfaces", str(ctx.exception))
        self.assertIn("network='default'", str(ctx.exception))

    def test_experiment_mode_rejects_bridge_interface(self):
        """Experiment mode must reject host bridge interfaces (e.g. virbr0, br0)."""
        iface = (
            "<interface type='bridge'>\n"
            "  <source bridge='br0'/>\n"
            "  <model type='virtio'/>\n"
            "  <mac address='52:54:00:aa:bb:cc'/>\n"
            "</interface>"
        )
        xml = self.make_domain_xml(iface)
        with self.assertRaises(IsolationError) as ctx:
            verify_domain_isolation(xml, mode=MODE_EXPERIMENT)
        self.assertIn("bridge='br0'", str(ctx.exception))

    def test_experiment_mode_rejects_direct_macvtap_interface(self):
        """Experiment mode must reject direct / macvtap physical NIC attachments."""
        iface = (
            "<interface type='direct'>\n"
            "  <source dev='eth0' mode='bridge'/>\n"
            "  <model type='virtio'/>\n"
            "</interface>"
        )
        xml = self.make_domain_xml(iface)
        with self.assertRaises(IsolationError) as ctx:
            verify_domain_isolation(xml, mode=MODE_EXPERIMENT)
        self.assertIn("type='direct'", str(ctx.exception))
        self.assertIn("dev='eth0'", str(ctx.exception))

    def test_experiment_mode_rejects_user_slirp_interface(self):
        """Experiment mode must reject user-mode SLIRP networking."""
        iface = (
            "<interface type='user'>\n"
            "  <model type='virtio'/>\n"
            "</interface>"
        )
        xml = self.make_domain_xml(iface)
        with self.assertRaises(IsolationError) as ctx:
            verify_domain_isolation(xml, mode=MODE_EXPERIMENT)
        self.assertIn("type='user'", str(ctx.exception))

    def test_experiment_mode_rejects_ethernet_tap_interface(self):
        """Experiment mode must reject generic ethernet / tap interfaces."""
        iface = (
            "<interface type='ethernet'>\n"
            "  <target dev='tap0'/>\n"
            "  <model type='virtio'/>\n"
            "</interface>"
        )
        xml = self.make_domain_xml(iface)
        with self.assertRaises(IsolationError) as ctx:
            verify_domain_isolation(xml, mode=MODE_EXPERIMENT)
        self.assertIn("type='ethernet'", str(ctx.exception))

    def test_experiment_mode_rejects_socket_tunnel_interfaces(self):
        """Experiment mode must reject TCP/UDP tunneling socket interfaces."""
        server_iface = (
            "<interface type='server'>\n"
            "  <source address='127.0.0.1' port='1234'/>\n"
            "  <model type='virtio'/>\n"
            "</interface>"
        )
        xml = self.make_domain_xml(server_iface)
        with self.assertRaises(IsolationError) as ctx:
            verify_domain_isolation(xml, mode=MODE_EXPERIMENT)
        self.assertIn("type='server'", str(ctx.exception))

        client_iface = (
            "<interface type='client'>\n"
            "  <source address='127.0.0.1' port='1234'/>\n"
            "  <model type='virtio'/>\n"
            "</interface>"
        )
        xml_client = self.make_domain_xml(client_iface)
        with self.assertRaises(IsolationError) as ctx:
            verify_domain_isolation(xml_client, mode=MODE_EXPERIMENT)
        self.assertIn("type='client'", str(ctx.exception))

    def test_experiment_mode_rejects_vhostuser_interface(self):
        """Experiment mode must reject vhost-user interfaces."""
        iface = (
            "<interface type='vhostuser'>\n"
            "  <source type='unix' path='/tmp/vhost0.sock' mode='server'/>\n"
            "  <model type='virtio'/>\n"
            "</interface>"
        )
        xml = self.make_domain_xml(iface)
        with self.assertRaises(IsolationError) as ctx:
            verify_domain_isolation(xml, mode=MODE_EXPERIMENT)
        self.assertIn("type='vhostuser'", str(ctx.exception))

    def test_experiment_mode_rejects_multi_nic(self):
        """Experiment mode rejects multi-interface configurations and lists all devices."""
        multi = (
            "<interface type='network'><source network='default'/></interface>\n"
            "<interface type='bridge'><source bridge='br0'/></interface>"
        )
        xml = self.make_domain_xml(multi)
        with self.assertRaises(IsolationError) as ctx:
            verify_domain_isolation(xml, mode=MODE_EXPERIMENT)
        msg = str(ctx.exception)
        self.assertIn("detected 2 attached interface(s)", msg)
        self.assertIn("NIC #1 (type='network'", msg)
        self.assertIn("NIC #2 (type='bridge'", msg)

    # -------------------------------------------------------------------------
    # Provisioning Mode Tests (Exactly 1 approved NAT virtio NIC permitted)
    # -------------------------------------------------------------------------

    def test_provisioning_mode_accepts_approved_virtio_nat(self):
        """Provisioning mode accepts exactly one approved virtio NAT NIC."""
        iface = (
            "<interface type='network'>\n"
            "  <source network='default'/>\n"
            "  <model type='virtio'/>\n"
            "</interface>"
        )
        xml = self.make_domain_xml(iface)
        report = verify_domain_isolation(xml, mode=MODE_PROVISIONING, allowed_network="default")
        self.assertFalse(report["isolated"])
        self.assertEqual(report["mode"], MODE_PROVISIONING)
        self.assertEqual(report["interface_count"], 1)
        self.assertEqual(report["interfaces"][0]["network"], "default")
        self.assertEqual(report["interfaces"][0]["model"], "virtio")

    def test_provisioning_mode_rejects_zero_interfaces(self):
        """Provisioning mode requires an active provisioning network interface."""
        xml = self.make_domain_xml()
        with self.assertRaises(IsolationError) as ctx:
            verify_domain_isolation(xml, mode=MODE_PROVISIONING)
        self.assertIn("permits exactly one provisioning interface, found 0", str(ctx.exception))

    def test_provisioning_mode_rejects_non_approved_network(self):
        """Provisioning mode rejects networks other than the configured provisioning network."""
        iface = (
            "<interface type='network'>\n"
            "  <source network='campus-lan'/>\n"
            "  <model type='virtio'/>\n"
            "</interface>"
        )
        xml = self.make_domain_xml(iface)
        with self.assertRaises(IsolationError) as ctx:
            verify_domain_isolation(xml, mode=MODE_PROVISIONING, allowed_network="default")
        self.assertIn("does not match approved 'default'", str(ctx.exception))

    def test_provisioning_mode_rejects_bridge_or_direct_interfaces(self):
        """Provisioning mode rejects non-NAT interfaces (bridge, direct, etc.)."""
        bridge_iface = (
            "<interface type='bridge'>\n"
            "  <source bridge='br0'/>\n"
            "  <model type='virtio'/>\n"
            "</interface>"
        )
        xml = self.make_domain_xml(bridge_iface)
        with self.assertRaises(IsolationError) as ctx:
            verify_domain_isolation(xml, mode=MODE_PROVISIONING)
        self.assertIn("must have type='network', found type='bridge'", str(ctx.exception))

    def test_provisioning_mode_rejects_non_virtio_model(self):
        """Provisioning mode requires virtio NIC model."""
        iface = (
            "<interface type='network'>\n"
            "  <source network='default'/>\n"
            "  <model type='e1000'/>\n"
            "</interface>"
        )
        xml = self.make_domain_xml(iface)
        with self.assertRaises(IsolationError) as ctx:
            verify_domain_isolation(xml, mode=MODE_PROVISIONING)
        self.assertIn("must be 'virtio'", str(ctx.exception))

    def test_provisioning_mode_rejects_multiple_interfaces(self):
        """Provisioning mode rejects multiple attached interfaces."""
        multi = (
            "<interface type='network'><source network='default'/><model type='virtio'/></interface>\n"
            "<interface type='network'><source network='default'/><model type='virtio'/></interface>"
        )
        xml = self.make_domain_xml(multi)
        with self.assertRaises(IsolationError) as ctx:
            verify_domain_isolation(xml, mode=MODE_PROVISIONING)
        self.assertIn("permits exactly one provisioning interface, found 2", str(ctx.exception))

    # -------------------------------------------------------------------------
    # Mode-Agnostic & Fail-Closed Behavior
    # -------------------------------------------------------------------------

    def test_invalid_mode_raises_isolation_error(self):
        """Specifying an unknown mode raises IsolationError."""
        xml = self.make_domain_xml()
        with self.assertRaises(IsolationError) as ctx:
            verify_domain_isolation(xml, mode="promiscuous")
        self.assertIn("Invalid mode 'promiscuous'", str(ctx.exception))

    def test_allow_any_mode_accepts_valid_isolated_or_provisioning(self):
        """allow_any_mode validates either zero NICs or one approved NAT NIC."""
        xml_isolated = self.make_domain_xml()
        rep_iso = verify_domain_isolation(xml_isolated, allow_any_mode=True)
        self.assertTrue(rep_iso["isolated"])

        xml_prov = self.make_domain_xml(
            "<interface type='network'><source network='default'/><model type='virtio'/></interface>"
        )
        rep_prov = verify_domain_isolation(xml_prov, allow_any_mode=True)
        self.assertFalse(rep_prov["isolated"])

        # But rejects bridge even with allow_any_mode
        xml_bridge = self.make_domain_xml("<interface type='bridge'><source bridge='br0'/></interface>")
        with self.assertRaises(IsolationError):
            verify_domain_isolation(xml_bridge, allow_any_mode=True)

    def test_malformed_xml_fails_closed(self):
        """Malformed XML fails closed with IsolationError."""
        with self.assertRaises(IsolationError):
            audit_domain_interfaces("<domain><unclosed>")
        with self.assertRaises(IsolationError):
            audit_domain_interfaces("")
        with self.assertRaises(IsolationError):
            verify_domain_isolation("not valid xml", mode=MODE_EXPERIMENT)

    # -------------------------------------------------------------------------
    # Helper & Formatting Tests
    # -------------------------------------------------------------------------

    def test_format_isolation_summary(self):
        """format_isolation_summary formats status messages appropriately."""
        isolated_rep = {
            "isolated": True,
            "summary": "Domain is fully isolated (0 network interfaces attached).",
        }
        self.assertEqual(
            format_isolation_summary(isolated_rep),
            "[VM ISOLATION] Verified: Domain is fully isolated (0 network interfaces attached).",
        )

        warning_rep = {
            "isolated": False,
            "summary": "Domain is in provisioning mode with 1 approved NAT interface.",
        }
        self.assertEqual(
            format_isolation_summary(warning_rep),
            "[VM ISOLATION] WARNING: Domain is in provisioning mode with 1 approved NAT interface.",
        )


if __name__ == "__main__":
    unittest.main()

