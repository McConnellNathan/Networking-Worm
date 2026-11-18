#!/usr/bin/env python3
"""Replay every past experiment in the observer UI.

Reads ./experiments/library.sqlite in the directory you run it from, the
same place containment/run_experiment.py writes to by default.

Usage:
  python3 replay.py [--library PATH]
  make replays
"""

import argparse
import sys
from pathlib import Path

import observer


def default_library():
    """The library under the current directory, resolved when the command runs."""
    return Path.cwd() / "experiments" / "library.sqlite"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--library", type=Path, default=default_library(),
                        help="Default: ./experiments/library.sqlite")
    parser.add_argument("--http-port", type=int, default=7001)
    parser.add_argument("--no-open-ui", action="store_true")
    args = parser.parse_args(argv)
    args.library = args.library.absolute()
    if not args.library.is_file():
        print(f"No experiments yet ({args.library} does not exist). Run one first: make experiment",
              file=sys.stderr)
        return 1
    forwarded = ["--db", str(args.library), "--http-port", str(args.http_port)]
    if args.no_open_ui:
        forwarded.append("--no-open-ui")
    return observer.main(forwarded)


if __name__ == "__main__":
    sys.exit(main())
