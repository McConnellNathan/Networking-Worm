#!/usr/bin/env python3
"""Replay every past experiment in the observer UI.

Reads ./experiments/library.sqlite in the directory you run it from, the
same place containment/run_experiment.py writes to by default. The Analysis
panel shows, and on first view writes, each experiment's graphs and tables
under --output-dir (default ./output, also in the directory you run it from).

Usage:
  python3 replay.py [--library PATH] [--output-dir PATH] [--http-port PORT] [--idle-exit SECONDS]
  make replays

Stops on the UI's Exit button, Ctrl-C, or after --idle-exit seconds (default
300) with no browser window polling the UI. While it runs it holds the library
open (a shared lock), so `make clear-experiments` refuses until it exits.
"""

import argparse
import errno
import sys
from pathlib import Path

import experiment_library
import experiment_names
import observer

# The UI polls every second while open; a hidden browser tab may poll only once a
# minute, so the idle limit must stay well above 60 s.
DEFAULT_IDLE_EXIT = 300


def default_library():
    """The library under the current directory, resolved when the command runs."""
    return Path.cwd() / "experiments" / "library.sqlite"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--library", type=Path, default=default_library(),
                        help="Default: ./experiments/library.sqlite")
    # 0 = any free port; the observer prints the address and opens it. A fixed
    # default (7001) collided with a live observer, a forgotten replay or an
    # editor port forward.
    parser.add_argument("--http-port", type=int, default=0,
                        help="UI port (default 0 = any free port)")
    parser.add_argument("--idle-exit", type=int, default=DEFAULT_IDLE_EXIT, metavar="SECONDS",
                        help="Exit after this long with no UI open (default 300; 0 = never)")
    parser.add_argument("--output-dir", type=Path, default=None,
                        help="Analysis output root (default: ./output)")
    parser.add_argument("--no-open-ui", action="store_true")
    args = parser.parse_args(argv)
    args.library = args.library.absolute()
    output_dir = args.output_dir if args.output_dir is not None else experiment_names.default_output_root()
    args.output_dir = output_dir.absolute()
    if not args.library.is_file():
        return _no_experiments(args.library)
    try:
        with experiment_library.hold_shared(args.library.parent):
            # It may have been cleared between the check above and taking the lock.
            if not args.library.is_file():
                return _no_experiments(args.library)
            return _serve(args)
    except experiment_library.LibraryBusy as error:
        print(f"Cannot open the library: {error}.", file=sys.stderr)
        return 1


def _no_experiments(library):
    print(f"No experiments yet ({library} does not exist). Run one first: make experiment",
          file=sys.stderr)
    return 1


def _serve(args):
    # A replay receives no node reports, so its report listener takes any free port
    # (0): a leftover replay or observer on 7000 can never block it.
    forwarded = ["--db", str(args.library), "--report-port", "0",
                 "--http-port", str(args.http_port), "--idle-exit", str(args.idle_exit)]
    if args.no_open_ui:
        forwarded.append("--no-open-ui")
    forwarded += ["--output-dir", str(args.output_dir)]
    try:
        return observer.main(forwarded)
    except OSError as exc:
        if exc.errno != errno.EADDRINUSE:
            raise
        print(f"Port {args.http_port} is already in use (another replay or observer, or an editor "
              "port forward).\n"
              "Stop that process, or run without --http-port to let the OS pick a free port.",
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
