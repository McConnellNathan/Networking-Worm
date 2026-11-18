#!/usr/bin/env python3
"""Clear the library: `make clear-experiments`.

Deletes every experiment at once: removes the library database
(experiments/library.sqlite and its SQLite sidecar files) and every raw copy
(experiments/runs/). It lists what it will remove and asks first.

Kept: the analysis output (./output/), the VM, and any experiment still waiting
on the VM disk (experiments/unsynced.json), which arrives in the cleared library
at the next sync. Nothing outside the experiments folder is touched.

It refuses while a replay is open (close it with the replay's Exit button).

Usage:
  python3 containment/host/clear_experiments.py [--yes] [--experiments-dir PATH]
  make clear-experiments               (YES=1 skips the prompt)
"""

import argparse
import sqlite3
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import experiment_library  # noqa: E402
from containment.run_experiment import UNSYNCED_MARKER, default_experiments_dir  # noqa: E402


def confirm(assume_yes, prompt, isatty):
    """Same rules as `make clean`: --yes skips the question; no terminal means no."""
    if assume_yes:
        return True
    if not isatty():
        print("No terminal to confirm on; rerun with YES=1 (or --yes).", file=sys.stderr)
        return False
    return prompt("Proceed? [y/N] ").strip().lower() in ("y", "yes")


def count_experiments(library):
    """``"N experiments"`` from a read-only look at the library, or ``"unreadable"``."""
    try:
        connection = sqlite3.connect(f"{library.resolve().as_uri()}?mode=ro", uri=True)
        try:
            (count,) = connection.execute("SELECT count(*) FROM runs").fetchone()
        finally:
            connection.close()
    except sqlite3.Error:
        return "unreadable"
    return f"{count} experiment{'' if count == 1 else 's'}"


def main(argv=None, *, prompt=input, isatty=sys.stdin.isatty):
    parser = argparse.ArgumentParser(description="Delete every experiment in the library.")
    parser.add_argument("--yes", action="store_true", help="Do not ask for confirmation")
    parser.add_argument("--experiments-dir", type=Path, default=default_experiments_dir(),
                        help="Default: ./experiments")
    args = parser.parse_args(argv)
    experiments_dir = args.experiments_dir.absolute()
    library = experiments_dir / experiment_library.LIBRARY_NAME
    raw_copies = experiments_dir / experiment_library.RAW_COPIES

    if not experiments_dir.is_dir():
        print(f"Nothing to clear: {experiments_dir} does not exist.")
        return 0
    # Held until the library is gone, so no replay can open it meanwhile.
    lock = experiment_library.try_exclusive(experiments_dir)
    if lock is None:
        print("A replay is open, so the library cannot be cleared.\n"
              "Close it with the replay's Exit button, then run this again.", file=sys.stderr)
        return 1
    with lock:
        files = experiment_library.library_files(experiments_dir)
        has_raw = raw_copies.is_symlink() or raw_copies.exists()
        if not files and not has_raw:
            print(f"Nothing to clear: the library in {experiments_dir} is empty.")
            return 0

        print("This deletes every experiment in the library:")
        if library in files:
            print(f"  - {library} ({count_experiments(library)})")
        for path in files:
            if path != library:
                print(f"  - {path}")
        if has_raw:
            print(f"  - {raw_copies}/ (the raw copies)")
        print("Analysis output folders (./output/) and the VM are kept.")
        if (experiments_dir / UNSYNCED_MARKER).is_file():
            print("The experiment still waiting on the VM disk is kept; "
                  "it arrives in the cleared library at the next sync.")
        else:
            print("Any experiment still waiting on the VM disk is kept.")
        if not confirm(args.yes, prompt, isatty):
            print("Nothing removed.")
            return 1
        try:
            experiment_library.clear_library(experiments_dir)
        except OSError as error:
            print(f"Clearing stopped part-way: {error}\n"
                  "Run it again to finish; nothing outside the experiments folder was touched.",
                  file=sys.stderr)
            return 1
    print("The library is empty.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
