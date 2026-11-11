#!/usr/bin/env python3
"""Reset the experiment testbed to a clean state without modifying host networking.

Usage:
  python3 containment/reset_network.py [--no-archive] [--archive-dir path] [--config path]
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
        description="Reset the containment environment to a clean state from the gold snapshot."
    )
    parser.add_argument(
        "--no-archive",
        action="store_true",
        help="Skip archiving previous experiment run logs",
    )
    parser.add_argument(
        "--archive-dir",
        type=Path,
        default=None,
        help="Custom destination directory for archived experiment logs",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=orchestrator.DEFAULT_CONFIG_PATH,
        help="Path to VM TOML configuration",
    )
    args = parser.parse_args(argv)

    try:
        result = orchestrator.reset_experiment_network(
            config_path=args.config,
            archive=not args.no_archive,
            archive_dir=args.archive_dir,
            force=True,
        )

        print(f"Reset {result['vm_name']} to clean state.")
        print(f"Active disk:     {result['target_disk']}")
        if result.get("reverted_from_gold"):
            print(f"Restored from:   {result['gold_disk']} (gold snapshot)")
        else:
            print("Recreated fresh COW overlay from base image.")
        if result.get("archived_logs"):
            print(f"Archived logs:   {result['archived_logs']}")
        return 0

    except Exception as exc:  # noqa: BLE001
        print(f"Failed to reset testbed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

