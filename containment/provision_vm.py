#!/usr/bin/env python3
"""Provision the experiment VM's disk and create the gold snapshot.

Provisioning bakes Podman, the experiment user, the container images and the
messaging code into the VM disk with virt-customize, then saves it as the gold
snapshot that every experiment starts from. The VM itself never gets a network
interface; only the temporary libguestfs appliance has outbound access.

Re-run it after changing node.py, observer.py, experiment_names.py,
experiment_library.py, protocol/ or infections/.

Usage:
  python3 containment/provision_vm.py              # (re-)provision
  python3 containment/provision_vm.py --if-needed  # only if no gold snapshot yet
  python3 containment/provision_vm.py --check      # exit 0 if provisioned, else 1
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

from containment.host import orchestrator, vm  # noqa: E402
from containment.host.preflight import PreflightError  # noqa: E402
from containment.run_experiment import UNSYNCED_MARKER, default_experiments_dir  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description="Provision the experiment VM and create its gold snapshot.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true",
                      help="Only report whether the gold snapshot exists (exit 0) or not (exit 1)")
    mode.add_argument("--if-needed", action="store_true",
                      help="Provision only when no gold snapshot exists yet")
    parser.add_argument("--config", type=Path, default=orchestrator.DEFAULT_CONFIG_PATH,
                        help="Path to VM TOML configuration")
    parser.add_argument("--experiments-dir", type=Path, default=default_experiments_dir(),
                        help="Where run_experiment.py records unsynced results (default: ./experiments)")
    args = parser.parse_args(argv)

    try:
        provisioned = orchestrator.is_provisioned(args.config)
        if args.check:
            print("[PROVISIONED]" if provisioned else "[NOT PROVISIONED] No gold snapshot; run 'make provision'.")
            return 0 if provisioned else 1
        if args.if_needed and provisioned:
            print("VM already provisioned (gold snapshot present).")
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
