#!/usr/bin/env python3
"""Replay every past experiment in the observer UI.

Usage:
  python3 replays.py
  make replays
"""

import argparse
import sys
from pathlib import Path

import observer

DEFAULT_LIBRARY = Path(__file__).resolve().parent / "experiments" / "library.sqlite"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--library", type=Path, default=DEFAULT_LIBRARY)
    parser.add_argument("--http-port", type=int, default=7001)
    parser.add_argument("--no-open-ui", action="store_true")
    args = parser.parse_args(argv)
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
