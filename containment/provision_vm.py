#!/usr/bin/env python3
"""Provision the experiment VM's disk and create the gold snapshot.

Provisioning bakes Podman, the experiment user, the container images and the
messaging code into the VM disk with virt-customize, then saves it as the gold
snapshot that every experiment starts from. The VM itself never gets a network
interface; only the temporary libguestfs appliance has outbound access.

A SHA-256 fingerprint of everything baked in (the messaging code, containers/
and containment/guest/) is saved next to the gold snapshot. When any of those
files changes, the snapshot is stale and `make experiment` re-provisions it.
Topology TOMLs are uploaded before every boot, so editing them needs no rebuild.

Usage:
  python3 containment/provision_vm.py              # (re-)provision
  python3 containment/provision_vm.py --if-needed  # only if the gold snapshot is missing or stale
  python3 containment/provision_vm.py --check      # exit 0 if the gold snapshot is current, else 1
  make provision
"""

import argparse
import subprocess
import sys
from pathlib import Path

# Ensure repository root is on sys.path
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from containment.host import orchestrator, preflight, vm  # noqa: E402
from containment.host.preflight import PreflightError  # noqa: E402
from containment.run_experiment import UNSYNCED_MARKER, default_experiments_dir  # noqa: E402

MAX_CHANGES_SHOWN = 10


def describe_state(state, changed):
    if state == "current":
        return "[PROVISIONED]"
    if state == "missing":
        return "[NOT PROVISIONED] No gold snapshot; run 'make provision'."
    lines = ["[STALE] Gold snapshot is out of date:"]
    lines += [f"  {path}" for path in changed[:MAX_CHANGES_SHOWN]]
    if len(changed) > MAX_CHANGES_SHOWN:
        lines.append(f"  ... and {len(changed) - MAX_CHANGES_SHOWN} more")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Provision the experiment VM and create its gold snapshot.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true",
                      help="Only report whether the gold snapshot is current (exit 0), or missing or stale (exit 1)")
    mode.add_argument("--if-needed", action="store_true",
                      help="Provision only when the gold snapshot is missing or stale")
    parser.add_argument("--config", type=Path, default=orchestrator.DEFAULT_CONFIG_PATH,
                        help="Path to VM TOML configuration")
    parser.add_argument("--experiments-dir", type=Path, default=default_experiments_dir(),
                        help="Where run_experiment.py records unsynced results (default: ./experiments)")
    args = parser.parse_args(argv)
    # Arch hosts with a root-only EFI /boot: point libguestfs at /usr/lib/modules.
    preflight.apply_guestfs_env()

    try:
        if args.check or args.if_needed:
            state, changed = orchestrator.provisioning_state(args.config)
            if args.check:
                print(describe_state(state, changed))
                return 0 if state == "current" else 1
            if state == "current":
                print("VM already provisioned (gold snapshot is current).")
                return 0

        if (args.experiments_dir / UNSYNCED_MARKER).is_file():
            print(
                "The previous experiment's results are still on the VM disk and provisioning would erase them.\n"
                "  Copy them out first:   python3 containment/run_experiment.py --sync-only",
                file=sys.stderr,
            )
            return 1

        print("Provisioning the VM disk (downloads packages and container images)...")
        result = orchestrator.auto_provision_vm(config_path=args.config)
        print(result["message"])
        return 0

    except subprocess.CalledProcessError as exc:
        # virt-customize has already printed its own error output.
        print(f"\nProvisioning failed: {exc.cmd[0]} exited with status {exc.returncode}.\n", file=sys.stderr)
        return 1
    except (orchestrator.OrchestrationError, PreflightError, vm.VMError) as exc:
        print(f"\nProvisioning failed: {exc}\n", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
