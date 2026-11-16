#!/usr/bin/env python3
"""Cleanly stop the experiment VM through libvirt.

Usage:
  python3 containment/stop_network.py [--now] [--timeout 5.0] [--config path]
"""

import argparse
import sys
from pathlib import Path

# Ensure repository root is on sys.path
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from containment.host import orchestrator


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Cleanly stop the isolated experiment VM with fast auto-fallback."
    )
    parser.add_argument(
        "--now", "-f", "--force",
        dest="force",
        action="store_true",
        help="Instantly kill VM process without waiting for graceful ACPI shutdown",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=orchestrator.DEFAULT_SHUTDOWN_TIMEOUT,
        help=f"Graceful shutdown timeout in seconds before auto-fallback (default: {orchestrator.DEFAULT_SHUTDOWN_TIMEOUT})",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=orchestrator.DEFAULT_CONFIG_PATH,
        help="Path to VM TOML configuration",
    )
    args = parser.parse_args(argv)

    try:
        result = orchestrator.stop_experiment_network(
            config_path=args.config,
            timeout=args.timeout,
            force=args.force,
        )

        print(result["message"])
        print(f"VM '{result['vm_name']}' is stopped.")
        return 0

    except Exception as exc:  # noqa: BLE001
        print(f"Failed to stop VM: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

