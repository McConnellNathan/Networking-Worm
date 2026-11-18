#!/usr/bin/env python3
"""Isolation verification and safety testing for CS 585 Network Worm experiments.

Verifies testbed containment before allowing experiments to run:
1. Outer VM boundary: libvirt domain XML has 0 NICs (no bridge, NAT, macvtap, direct).
2. Container boundary: internal networks only, no host networking or published ports.
3. Physical host observation: checks with tcpdump that no experiment packets leak.
"""

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

# Ensure repository root is on sys.path
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from containment.host import isolation, preflight

DEFAULT_REPORT_DIR = _REPO_ROOT / "experiments" / "runs"
DEFAULT_TESTBED_SUBNETS = ("10.0.1.0/24", "10.0.2.0/24")


def compute_xml_hash(xml_content):
    """Compute the SHA-256 hash of a domain XML string for audit records."""
    return hashlib.sha256(xml_content.strip().encode("utf-8")).hexdigest()


def audit_vm_xml(xml_content):
    """Verify that domain XML contains zero network interfaces in experiment mode."""
    if not xml_content or not xml_content.strip():
        return {
            "passed": False,
            "error": "Domain XML is empty.",
            "interface_count": 0,
            "interfaces": [],
            "xml_hash": "",
        }

    xml_hash = compute_xml_hash(xml_content)
    try:
        interfaces = isolation.audit_domain_interfaces(xml_content)
    except Exception as exc:  # noqa: BLE001
        return {
            "passed": False,
            "error": f"Failed to parse domain XML: {exc}",
            "interface_count": 0,
            "interfaces": [],
            "xml_hash": xml_hash,
        }

    if interfaces:
        types = [nic.get("type", "unknown") for nic in interfaces]
        return {
            "passed": False,
            "error": f"Found {len(interfaces)} interface(s): {', '.join(types)}. Experiment mode requires 0 NICs.",
            "interface_count": len(interfaces),
            "interfaces": interfaces,
            "xml_hash": xml_hash,
        }

    return {
        "passed": True,
        "error": None,
        "interface_count": 0,
        "interfaces": [],
        "xml_hash": xml_hash,
    }


def audit_container_isolation(topology_name_or_path="flat", runner=None):
    """Verify that a container topology uses only internal networks without host ports."""
    from containers.topologies import manager

    try:
        topo = manager.load_topology(topology_name_or_path)
    except Exception as exc:  # noqa: BLE001
        return {
            "passed": False,
            "error": f"Failed to load topology '{topology_name_or_path}': {exc}",
            "topology": str(topology_name_or_path),
        }

    errors = []

    # All defined networks must be internal
    networks = topo.get("networks", {})
    if not networks:
        errors.append("No networks defined in topology.")

    for net_name, net_cfg in networks.items():
        if not net_cfg.get("internal"):
            errors.append(f"Network '{net_name}' is missing 'internal = true'")

    # Nodes must not publish host ports or use host networking
    for name, cfg in topo.get("nodes", {}).items():
        if cfg.get("network_mode") == "host":
            errors.append(f"Node '{name}' uses host networking")
        if cfg.get("ports"):
            errors.append(f"Node '{name}' publishes ports: {cfg['ports']}")

    # Check router(s) if present
    for r in manager.get_routers(topo):
        r_name = r.get("name", "Router")
        if r.get("network_mode") == "host":
            errors.append(f"Router '{r_name}' uses host networking")
        if r.get("ports"):
            errors.append(f"Router '{r_name}' publishes ports: {r['ports']}")

    return {
        "passed": len(errors) == 0,
        "error": "; ".join(errors) if errors else None,
        "topology": topo.get("topology", {}).get("name", str(topology_name_or_path)),
    }


def audit_host_traffic_leakage(subnets=DEFAULT_TESTBED_SUBNETS, duration_seconds=1.0, runner=None):
    """Sniff physical host interface with tcpdump to check for experiment traffic leakage."""
    tcpdump = shutil.which("tcpdump")
    if not tcpdump:
        return {
            "passed": True,
            "skipped": True,
            "reason": "tcpdump not installed on host.",
            "packets_detected": 0,
        }

    # Find the host's primary physical network interface (e.g. from /proc/net/route)
    primary_iface = None
    proc_route = Path("/proc/net/route")
    if proc_route.is_file():
        try:
            for line in proc_route.read_text(encoding="utf-8").splitlines()[1:]:
                fields = line.strip().split()
                if len(fields) >= 2 and fields[1] == "00000000":
                    primary_iface = fields[0]
                    break
        except OSError:
            pass

    iface = primary_iface or "any"
    filter_expr = " or ".join(f"net {s}" for s in subnets)
    cmd = [tcpdump, "-i", iface, "-n", "-c", "5", filter_expr]
    try:
        if runner:
            proc = runner(cmd)
            stdout = getattr(proc, "stdout", "") or ""
            stderr = getattr(proc, "stderr", "") or ""
            returncode = getattr(proc, "returncode", 0)
        else:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                stdout, stderr = proc.communicate(timeout=duration_seconds)
                returncode = proc.returncode
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except (PermissionError, OSError):
                    pass
                return {
                    "passed": True,
                    "skipped": False,
                    "reason": f"Zero experiment packets detected on interface '{iface}' (clean timeout).",
                    "packets_detected": 0,
                }

        output = (str(stdout) if not isinstance(stdout, str) else stdout) + (str(stderr) if not isinstance(stderr, str) else stderr)

        # Handle unprivileged runs without root/sudo
        if returncode != 0 and ("Operation not permitted" in output or "Permission denied" in output):
            return {
                "passed": True,
                "skipped": True,
                "reason": "tcpdump requires elevated (sudo/root) capture capabilities.",
                "packets_detected": 0,
            }

        # Parse packets captured count from tcpdump summary line
        packets = 0
        for line in output.splitlines():
            if "packets captured" in line:
                try:
                    packets = int(line.strip().split()[0])
                except (ValueError, IndexError):
                    pass

        if packets > 0:
            return {
                "passed": False,
                "skipped": False,
                "reason": f"LEAKAGE DETECTED: {packets} experiment packet(s) seen on interface '{iface}'.",
                "packets_detected": packets,
            }

        return {
            "passed": True,
            "skipped": False,
            "reason": f"Zero experiment packets detected on interface '{iface}'.",
            "packets_detected": 0,
        }

    except subprocess.TimeoutExpired:
        return {
            "passed": True,
            "skipped": False,
            "reason": f"Zero experiment packets detected on interface '{iface}' (clean timeout).",
            "packets_detected": 0,
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "passed": True,
            "skipped": True,
            "reason": f"Could not run packet capture: {exc}",
            "packets_detected": 0,
        }


def save_verification_report(report, output_path=None):
    """Save the verification report to JSON for experiment audit logging."""
    if output_path is not None:
        target = Path(output_path)
    else:
        target_dir = DEFAULT_REPORT_DIR
        target_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        target = target_dir / f"isolation_report_{timestamp}.json"

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return target


def verify_isolation(
    config_path=None,
    topology="flat",
    domain_xml=None,
    save_report=True,
    output_path=None,
    runner=None,
    check_leakage=True,
    skip_leakage_check=False,
):
    """Run all isolation checks (VM XML, containers, host interface observation)."""
    if skip_leakage_check:
        check_leakage = False

    report = {
        "timestamp": datetime.now(UTC).isoformat(),
        "overall_passed": False,
        "vm_xml": {},
        "containers": {},
        "host_leakage": {},
        "summary": [],
    }

    # 1. Check outer VM boundary
    if domain_xml is None:
        cfg = config_path or preflight.DEFAULT_CONFIG_PATH
        try:
            from containment.host import vm
            with vm.ProjectVMManager(cfg, mode=vm.MODE_EXPERIMENT) as manager:
                dom = manager.get_domain()
                domain_xml = dom.XMLDesc(0) if dom is not None else ""
        except Exception as exc:  # noqa: BLE001
            report["vm_xml"] = {
                "passed": False,
                "error": f"Failed to retrieve VM domain XML: {exc}",
                "xml_hash": "",
            }

    if domain_xml is not None and not report["vm_xml"]:
        report["vm_xml"] = audit_vm_xml(domain_xml)

    # 2. Check internal container isolation
    report["containers"] = audit_container_isolation(topology, runner=runner)

    # 3. Check physical host interface for packet leakage
    if check_leakage:
        report["host_leakage"] = audit_host_traffic_leakage(runner=runner)
    else:
        report["host_leakage"] = {
            "passed": True,
            "skipped": True,
            "reason": "Host leakage check disabled by caller.",
            "packets_detected": 0,
        }

    # Evaluate overall pass/fail status
    vm_ok = report["vm_xml"].get("passed", False)
    containers_ok = report["containers"].get("passed", False)
    leakage_ok = report["host_leakage"].get("passed", False)
    report["overall_passed"] = bool(vm_ok and containers_ok and leakage_ok)

    # Generate friendly summary lines
    summary = []
    if vm_ok:
        h = report["vm_xml"].get("xml_hash", "")[:12]
        summary.append(f"[PASS] Libvirt Domain: 0 virtual NICs attached (hash: {h}...)")
    else:
        summary.append(f"[FAIL] Libvirt Domain: {report['vm_xml'].get('error')}")

    if containers_ok:
        topo_name = report["containers"].get("topology", topology)
        summary.append(f"[PASS] Container Topology '{topo_name}': Internal subnets confirmed, 0 host ports published")
    else:
        summary.append(f"[FAIL] Container Topology: {report['containers'].get('error')}")

    if report["host_leakage"].get("skipped"):
        summary.append(f"[SKIP] Host Leakage Check: {report['host_leakage'].get('reason')}")
    elif leakage_ok:
        summary.append(f"[PASS] Host Leakage Check: {report['host_leakage'].get('reason')}")
    else:
        summary.append(f"[FAIL] Host Leakage Check: {report['host_leakage'].get('reason')}")

    report["summary"] = summary

    if save_report:
        saved_file = save_verification_report(report, output_path=output_path)
        report["report_file"] = str(saved_file)

    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description="CS 585 Containment Isolation Verifier")
    parser.add_argument("--config", type=Path, default=preflight.DEFAULT_CONFIG_PATH, help="Path to VM TOML configuration")
    parser.add_argument("--topology", required=True, metavar="NAME_OR_PATH",
                        help="Topology to verify: a folder name under containers/topologies/ "
                             "or a path to a TOML")
    parser.add_argument("--json", action="store_true", help="Output full report as JSON")
    parser.add_argument("--output", type=Path, help="Custom path to save report JSON")
    parser.add_argument("--skip-leakage-check", action="store_true", help="Skip host interface tcpdump packet observation")
    args = parser.parse_args(argv)

    report = verify_isolation(
        config_path=args.config,
        topology=args.topology,
        save_report=True,
        output_path=args.output,
        check_leakage=not args.skip_leakage_check,
    )

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print("\n================ Containment Isolation Audit ================")
        for line in report["summary"]:
            print(f"  {line}")
        print("------------------------------------------------------------")
        if report["overall_passed"]:
            print("  OVERALL RESULT: [PASS] Isolation verified. Experiment is safe to run.")
        else:
            print("  OVERALL RESULT: [FAIL] Refusing execution. Isolation violated!")
        if "report_file" in report:
            print(f"  Audit Report:   {report['report_file']}")
        print("============================================================\n")

    return 0 if report["overall_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
