"""Write one experiment's analysis output from the command line.

Run it from the repository root, where ``make experiment`` puts ./experiments:

  python3 -m analysis <experiment-id-or-name> [--force] [--library PATH] [--output-root PATH]

The experiment is found by its ID first, then by its exact name. Files already
in its output folder are kept unless --force. Needs matplotlib
(python3 -m pip install --user -r requirements-analysis.txt).
"""

import argparse
import sys
from pathlib import Path

import experiment_names
from analysis import AnalysisError, generate
from analysis.history import open_library
from replay import default_library


def resolve(library, id_or_name):
    """The ID of the experiment whose ID, or else whose name, is ``id_or_name``."""
    with open_library(library) as store:
        experiments = store.runs()
    for key in ("id", "name"):
        for experiment in experiments:
            if experiment[key] == id_or_name:
                return experiment["id"]
    raise AnalysisError(f"no experiment with the ID or name {id_or_name!r} in {library}")


def parse(argv=None):
    parser = argparse.ArgumentParser(
        prog="python3 -m analysis",
        description="Write an experiment's graphs and tables (PDF/PNG, LaTeX/JSON/HTML).")
    parser.add_argument("experiment", metavar="EXPERIMENT_ID_OR_NAME",
                        help="The experiment's ID or its exact name")
    parser.add_argument("--force", action="store_true",
                        help="Regenerate files that already exist")
    parser.add_argument("--library", type=Path, default=default_library(),
                        help="Default: ./experiments/library.sqlite")
    parser.add_argument("--output-root", type=Path, default=experiment_names.default_output_root(),
                        help="Default: ./output")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse(argv)
    try:
        run_id = resolve(args.library, args.experiment)
        folder = generate(args.library, run_id, output_root=args.output_root, force=args.force)
    except AnalysisError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    print(f"Analysis: {folder}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
