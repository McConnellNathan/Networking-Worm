"""VM Network Isolation Verification and Fail-Closed Startup Enforcer.

Standalone, fail-closed verification functions to audit and enforce network
isolation on libvirt domain XML definitions.

Safety Invariant:
No propagation experiment is allowed to run while the Fedora VM has a network
interface capable of reaching the host LAN or Internet. Complete physical omission
of virtual network interfaces (0 interfaces in domain XML) is required during
experiment mode.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Any, Dict, List

MODE_EXPERIMENT = "experiment"
MODE_PROVISIONING = "provisioning"
VALID_MODES = (MODE_EXPERIMENT, MODE_PROVISIONING)


class IsolationError(Exception):
    """Raised when VM domain configuration violates network isolation constraints."""


def audit_domain_interfaces(xml: str) -> List[Dict[str, Any]]:
    """Inspect domain XML and detect all attached network interface devices.

    Audits standard libvirt interface types (network, bridge, direct/macvtap,
    user/slirp, ethernet/tap, vhostuser, socket tunnels, etc.).

    Returns a list of dictionaries describing each detected interface device.
    Raises IsolationError if the XML is malformed or unparseable.
    """
    if not isinstance(xml, str) or not xml.strip():
        raise IsolationError("Domain XML must be a non-empty string.")

    try:
        root = ET.fromstring(xml)
    except (ET.ParseError, TypeError) as exc:
        raise IsolationError(f"Cannot parse domain XML: {exc}") from exc

    interfaces: List[Dict[str, Any]] = []
    for iface in root.findall(".//interface"):
        source = iface.find("source")
        source_attrs = dict(source.attrib) if source is not None else {}
        model = iface.find("model")
        mac = iface.find("mac")
        target = iface.find("target")

        interfaces.append({
            "type": iface.get("type", "unknown"),
            "network": source_attrs.get("network"),
            "bridge": source_attrs.get("bridge"),
            "dev": source_attrs.get("dev"),
            "model": model.get("type") if model is not None else None,
            "mac": mac.get("address") if mac is not None else None,
            "target_dev": target.get("dev") if target is not None else None,
            "source": source_attrs,
        })

    return interfaces


def _validate_provisioning_nic(iface: Dict[str, Any], allowed_network: str) -> None:
    """Ensure a single interface matches the approved virtio NAT provisioning network."""
    if iface["type"] != "network":
        raise IsolationError(f"Provisioning interface must have type='network', found type='{iface['type']}'.")
    if iface.get("network") != allowed_network:
        raise IsolationError(
            f"Provisioning interface network '{iface.get('network')}' does not match approved '{allowed_network}'."
        )
    if iface.get("model") != "virtio":
        raise IsolationError(f"Provisioning interface model '{iface.get('model')}' must be 'virtio'.")


def verify_domain_isolation(
    xml: str,
    mode: str = MODE_EXPERIMENT,
    allowed_network: str = "default",
    allow_any_mode: bool = False,
) -> Dict[str, Any]:
    """Verify that domain XML satisfies network isolation rules for the given mode.

    Fail-closed policy:
    - MODE_EXPERIMENT: Prohibits all network interfaces (requires 0 NICs).
    - MODE_PROVISIONING: Permits exactly one approved virtio NAT NIC on allowed_network.
    - allow_any_mode: Accepts either 0 NICs or 1 approved provisioning NIC.

    Raises:
        IsolationError: If network configuration violates isolation rules.
    """
    if not allow_any_mode and mode not in VALID_MODES:
        raise IsolationError(f"Invalid mode '{mode}'; must be '{MODE_EXPERIMENT}' or '{MODE_PROVISIONING}'.")

    interfaces = audit_domain_interfaces(xml)

    if not allow_any_mode and mode == MODE_EXPERIMENT:
        if interfaces:
            details = [
                f"NIC #{i} (type='{nic['type']}'"
                + (f", network='{nic['network']}'" if nic.get("network") else "")
                + (f", bridge='{nic['bridge']}'" if nic.get("bridge") else "")
                + (f", dev='{nic['dev']}'" if nic.get("dev") else "")
                + ")"
                for i, nic in enumerate(interfaces, 1)
            ]
            raise IsolationError(
                f"Experiment mode strictly prohibits network interfaces, but detected {len(interfaces)} "
                f"attached interface(s):\n  - " + "\n  - ".join(details) + "\n"
                "Refusing experiment startup. Detach all network interfaces before running in experiment mode."
            )
        return {
            "isolated": True,
            "mode": MODE_EXPERIMENT,
            "interface_count": 0,
            "interfaces": [],
            "summary": "Domain is fully isolated (0 network interfaces attached).",
        }

    if not allow_any_mode and mode == MODE_PROVISIONING:
        if len(interfaces) != 1:
            raise IsolationError(f"Provisioning mode permits exactly one provisioning interface, found {len(interfaces)}.")
        _validate_provisioning_nic(interfaces[0], allowed_network)
        return {
            "isolated": False,
            "mode": MODE_PROVISIONING,
            "interface_count": 1,
            "interfaces": interfaces,
            "summary": f"Domain is in provisioning mode with 1 approved NAT interface ('{allowed_network}', virtio).",
        }

    # allow_any_mode: accept either 0 NICs or 1 approved provisioning NIC
    if len(interfaces) == 0:
        return {
            "isolated": True,
            "mode": "unspecified",
            "interface_count": 0,
            "interfaces": [],
            "summary": "Domain has 0 attached network interfaces (isolated).",
        }
    if len(interfaces) == 1:
        _validate_provisioning_nic(interfaces[0], allowed_network)
        return {
            "isolated": False,
            "mode": "provisioning",
            "interface_count": 1,
            "interfaces": interfaces,
            "summary": f"Domain has 1 approved provisioning NAT interface ('{allowed_network}', virtio).",
        }

    raise IsolationError(f"Domain contains unexpected interface count: {len(interfaces)}.")


def format_isolation_summary(report: Dict[str, Any]) -> str:
    """Format an isolation verification report into a clean string for console output."""
    status_tag = "[VM ISOLATION]"
    if report.get("isolated"):
        return f"{status_tag} Verified: {report['summary']}"
    return f"{status_tag} WARNING: {report['summary']}"
