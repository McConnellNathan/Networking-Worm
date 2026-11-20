#!/usr/bin/env python3
"""Start the containment experiment network with verified isolation.

Usage:
  python3 containment/start_network.py --topology NAME_OR_PATH [--config path]
  python3 containment/start_network.py --status
"""

import argparse
import sys
from pathlib import Path

# Ensure repository root is on sys.path
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from containers.topologies import manager as topology_manager
from containment.host import orchestrator, preflight
from containment.host.isolation import IsolationError
from containment.host.preflight import PreflightError
from containment.verify_isolation import verify_isolation


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Start the isolated Fedora Server VM and experiment container environment."
    )
    parser.add_argument(
        "--topology",
        metavar="NAME_OR_PATH",
        help="Topology to launch: a folder name under containers/topologies/ or a path to a TOML "
             "(required unless --status)",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=orchestrator.DEFAULT_CONFIG_PATH,
        help="Path to VM TOML configuration",
    )
    parser.add_argument(
        "--auto-provision",
        action="store_true",
        help="Automatically provision a fresh VM using virt-customize (no virsh or manual login needed)",
    )
    parser.add_argument(
        "--allow-unprovisioned",
        action="store_true",
        help="Bypass provisioning completion check (for development/testing only)",
    )
    parser.add_argument(
        "--mark-provisioned",
        action="store_true",
        help="Mark the existing VM overlay as provisioned and create the gold snapshot",
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="Check the status of the containment experiment network and exit without starting",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="When used with --status, output status information as machine-readable JSON",
    )
    parser.add_argument(
        "--skip-isolation-check",
        action="store_true",
        help="Bypass multi-layer isolation verification (for development/testing only)",
    )
    args = parser.parse_args(argv)
    # Arch hosts with a root-only EFI /boot: point libguestfs at /usr/lib/modules.
    preflight.apply_guestfs_env()

    if not args.status and args.topology is None:
        topologies, invalid = topology_manager.discover_topologies()
        for problem in invalid:
            print(f"Skipping invalid topology '{problem.name}' ({problem.path}): {problem.error}",
                  file=sys.stderr)
        parser.error(f"--topology is required; available: {', '.join(t.name for t in topologies)}")

    if args.status:
        try:
            status = orchestrator.get_experiment_network_status(args.config)
            if args.json:
                import json
                print(json.dumps(status, indent=2))
            else:
                vm_active = status.get("is_active", False)
                isolated = status.get("isolated", False)
                provisioned = status.get("provisioned", False)
                topology = status.get("configured_topology", "flat")

                print(f"VM Name:           {status.get('vm_name', 'unknown')}")
                print(f"VM Running:        {'YES (Active)' if vm_active else 'NO (Stopped)'}")
                print(f"Configured Mode:   {status.get('configured_mode', 'unknown')}")
                print(f"Network Isolation: {'VERIFIED (0 external NICs)' if isolated else 'WARNING: Interfaces detected or unverified'}")
                print(f"Provisioned State: {'PROVISIONED (Gold snapshot present)' if provisioned else 'UNPROVISIONED'}")
                print(f"Active Topology:   {topology}")
            return 0
        except Exception as exc:  # noqa: BLE001
            print(f"Failed to inspect status: {exc}", file=sys.stderr)
            return 1

    try:
        if args.auto_provision:
            print("Running automated guest provisioning...")
            prov_res = orchestrator.auto_provision_vm(config_path=args.config)
            print(f"{prov_res['message']}")

        if not args.skip_isolation_check:
            iso_report = verify_isolation(
                config_path=args.config,
                topology=args.topology,
                check_leakage=False,
                skip_leakage_check=True,
                save_report=True,
            )
            if not iso_report.get("overall_passed", False):
                print("\n[SECURITY BLOCKED] Isolation verification failed before experiment startup:\n", file=sys.stderr)
                for line in iso_report.get("summary", []):
                    print(f"  {line}", file=sys.stderr)
                print(file=sys.stderr)
                return 3

        result = orchestrator.start_experiment_network(
            config_path=args.config,
            topology=args.topology,
            require_provisioned=not args.allow_unprovisioned,
            mark_provisioned=args.mark_provisioned,
        )

        print(f"\nStarted {result['vm_name']} ({result['topology']} topology).")
        summary = str(result.get("isolation", {}).get("summary", "")).replace("[VM ISOLATION]", "").replace("Verified:", "").strip()
        print(f"Isolation: {summary}")
        print(f"Console:   virsh -c qemu:///system console {result['vm_name']} (exit with Ctrl + ])")
        print("Stop:      python3 containment/stop_network.py")
        print("Reset:     python3 containment/reset_network.py\n")
        return 0

    except orchestrator.ProvisioningIncompleteError as exc:
        print(f"\nCannot start: {exc}\n", file=sys.stderr)
        return 2
    except IsolationError as exc:
        print(f"\nIsolation check failed: {exc}\n", file=sys.stderr)
        return 3
    except PreflightError as exc:
        print(f"\nHost preflight check failed: {exc}\n", file=sys.stderr)
        return 4
    except Exception as exc:  # noqa: BLE001
        print(f"\nError: {exc}\n", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

