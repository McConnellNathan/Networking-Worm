#!/usr/bin/env python3
"""Run one whole experiment from the host with no person involved.

  reset the VM to the gold snapshot -> verify isolation -> start the VM
  -> the guest runs the experiment and powers off -> copy the results out
  -> merge them into ./experiments/library.sqlite
     (a run that recorded nothing also keeps every container's log)
  -> write each new experiment's analysis output into ./output/<name>/

The experiments directory defaults to ./experiments in the directory you run
the command from, which is where replay.py looks by default.

Without --topology, a terminal is shown a numbered list of the topologies
under containers/topologies/ to choose from, plus "Create a new topology",
which runs the topology wizard; anything else (a pipe, CI) gets
the list and an error, so nothing runs on a guess.

Usage:
  python3 containment/run_experiment.py [--topology NAME_OR_PATH]
  make experiment [TOPOLOGY=NAME_OR_PATH]
"""

import argparse
import json
import sys
import traceback
from datetime import datetime
from pathlib import Path

# Ensure repository root is on sys.path
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import analysis  # noqa: E402
import experiment_names  # noqa: E402
from containers.topologies import manager, picker, wizard  # noqa: E402
from containment.host import orchestrator, preflight, results  # noqa: E402
from containment.verify_isolation import verify_isolation  # noqa: E402

LIBRARY_NAME = "library.sqlite"
UNSYNCED_MARKER = "unsynced.json"
DEFAULT_BOOT_MARGIN = 300  # seconds for the VM to boot, clean up and power off


def sync_results(experiments_dir, disk):
    """Copy the database out of the stopped VM and merge it.

    Returns (folder, database, new ids, library), the arguments of report().
    """
    folder = experiments_dir / "runs" / datetime.now().strftime("%Y%m%d-%H%M%S")
    library = experiments_dir / LIBRARY_NAME
    try:
        database = results.copy_out(disk, folder)
    except results.ExperimentNeverStarted:
        # Nothing ran, so there is nothing to sync and nothing a reset could erase.
        (experiments_dir / UNSYNCED_MARKER).unlink(missing_ok=True)
        raise
    # A kept output folder (say, a deleted experiment's) is never taken over by a new name.
    new_runs = results.merge_into_library(
        database, library, output_root=experiment_names.default_output_root())
    (experiments_dir / UNSYNCED_MARKER).unlink(missing_ok=True)
    if not new_runs:
        # Only a run that recorded nothing keeps its container logs, to show why.
        try:
            results.copy_logs(disk, folder)
        except results.ResultsError as error:
            print(f"Warning: {error}", file=sys.stderr)
    return folder, database, new_runs, library


def report(folder, database, new_runs, library):
    """Print the summary. Returns 0 when at least one experiment was recorded."""
    print(f"Results:  {folder}")
    if not new_runs:
        print(
            "No experiment was recorded. The observer stopped before it started one, "
            "for example because a node or link never came up.",
            file=sys.stderr,
        )
        _point_at_logs(folder / results.LOGS_NAME)
        return 1
    for run in results.summarize(database, new_runs):
        print(
            f"Experiment {run['id']}: {run['status']}, ended by {run['reason']}, "
            f"{run['infected']} of {run['nodes']} nodes infected"
        )
        for infection in run["infections"]:
            if infection["by"] is None:
                print(f"  {infection['node']} (initially infected)")
            else:
                print(f"  {infection['by']} -> {infection['node']}")
    # The exact command, so it reads this library from whatever directory it is run in.
    print(f"View:     python3 {_REPO_ROOT / 'replay.py'} --library {library}")
    return 0


def _point_at_logs(logs):
    """Say where the observer, router and node logs are, and whose are missing."""
    if not logs.is_dir():
        print("No container logs were copied out of the VM.", file=sys.stderr)
        return
    print(f"Logs:     {logs}", file=sys.stderr)
    missing = logs / results.MISSING_LOGS
    if missing.is_file():
        for line in missing.read_text(encoding="utf-8", errors="replace").splitlines():
            name, _, reason = line.partition(": ")
            print(f"  No log for {name}: {reason}", file=sys.stderr)


def analyse(new_runs, library):
    """Write each new experiment's analysis output and print where it went.

    A failure, of any kind, is reported with the command that retries it and
    never raised: the experiment already succeeded and its recorded history is
    safe in the library, so the exit code must not change.
    """
    output_root = experiment_names.default_output_root()
    for run_id in new_runs:
        try:
            folder = analysis.generate(library, run_id, output_root=output_root)
        except Exception as error:  # noqa: BLE001 - reported below; the data is safe in the library
            if not isinstance(error, analysis.AnalysisError):
                # An unexpected error is a bug: show where it happened, not just its message.
                traceback.print_exc()
            print(
                f"Analysis of experiment {run_id} failed ({type(error).__name__}: {error}).\n"
                f"  The experiment is in the library. Retry: python3 -m analysis {run_id}",
                file=sys.stderr,
            )
            continue
        print(f"Analysis: {folder}")


def sync_report_and_analyse(experiments_dir, disk):
    """Sync, print the summary, then write the analysis output. Returns report()'s code."""
    folder, database, new_runs, library = sync_results(experiments_dir, disk)
    code = report(folder, database, new_runs, library)
    analyse(new_runs, library)
    return code


def choose_topology():
    """Ask a terminal which topology to run. Returns its name, or None.

    The menu ends with "Create a new topology", which runs the topology wizard
    and returns the name it wrote. None means nothing was chosen: input is not
    a terminal, input ended, or the wizard was cancelled. The reason and the
    choices are printed to stderr.
    """
    topologies, invalid = manager.discover_topologies()
    for problem in invalid:
        print(f"Skipping invalid topology '{problem.name}' ({problem.path}): {problem.error}",
              file=sys.stderr)
    if not sys.stdin.isatty():
        print("No --topology was given and input is not a terminal, so there is no one to ask.\n"
              "Available topologies:", file=sys.stderr)
        for line in picker.menu_lines(topologies):
            print(line, file=sys.stderr)
        print("Choose one with:\n"
              "  python3 containment/run_experiment.py --topology NAME_OR_PATH\n"
              "  make experiment TOPOLOGY=NAME_OR_PATH", file=sys.stderr)
        return None
    try:
        return picker.prompt_for_topology(
            topologies,
            actions=[picker.TopologyAction("Create a new topology", wizard.run_wizard)],
        )
    except picker.NoTopologyChosen as error:
        print(f"\n{error}", file=sys.stderr)
        return None


def default_experiments_dir():
    """./experiments under the current directory, resolved when the command runs."""
    return Path.cwd() / "experiments"


def parse(argv=None):
    """Parse the command line. Defaults that depend on the CWD are resolved now."""
    parser = argparse.ArgumentParser(description="Run one unattended, isolated experiment.")
    parser.add_argument("--topology", metavar="NAME_OR_PATH",
                        help="A folder name under containers/topologies/ or a path to a topology "
                             "TOML. Omit it to choose from a list.")
    parser.add_argument("--config", type=Path, default=orchestrator.DEFAULT_CONFIG_PATH,
                        help="Path to VM TOML configuration")
    parser.add_argument("--experiments-dir", type=Path, default=default_experiments_dir(),
                        help="Default: ./experiments")
    parser.add_argument("--boot-margin", type=float, default=DEFAULT_BOOT_MARGIN,
                        help="Extra seconds allowed for VM boot and power-off")
    parser.add_argument("--sync-only", action="store_true",
                        help="Only copy out the previous experiment's results; do not touch the VM")
    parser.add_argument("--discard-unsynced", action="store_true",
                        help="Reset the VM although the previous experiment's results were never copied out")
    args = parser.parse_args(argv)
    args.experiments_dir = args.experiments_dir.absolute()
    return args


def main(argv=None):
    args = parse(argv)
    # Arch hosts with a root-only EFI /boot: point libguestfs at /usr/lib/modules.
    preflight.apply_guestfs_env()
    experiments_dir = args.experiments_dir
    marker = experiments_dir / UNSYNCED_MARKER

    try:
        results.require_tools()

        if args.sync_only:
            if not marker.is_file():
                print("Nothing to sync: no experiment is waiting on the VM disk.")
                return 0
            return sync_report_and_analyse(experiments_dir, json.loads(marker.read_text())["disk"])

        if marker.is_file() and not args.discard_unsynced:
            print(
                "The previous experiment's results are still on the VM disk and a reset would erase them.\n"
                "  Copy them out first:   python3 containment/run_experiment.py --sync-only\n"
                "  Or throw them away:    python3 containment/run_experiment.py --discard-unsynced",
                file=sys.stderr,
            )
            return 1

        if args.topology is None:
            args.topology = choose_topology()
            if args.topology is None:
                return 2
        # Validated before the reset: a bad topology leaves the VM untouched.
        topology = manager.load_topology(args.topology)
        limit = (
            topology["topology"].get("join_timeout", manager.DEFAULT_JOIN_TIMEOUT)
            + topology["topology"].get("duration", manager.DEFAULT_DURATION)
            + args.boot_margin
        )

        print(f"Resetting the VM to the gold snapshot ({args.topology} topology)...")
        reset = orchestrator.reset_experiment_network(config_path=args.config, archive=False, force=True)
        marker.unlink(missing_ok=True)

        isolation_report = verify_isolation(
            config_path=args.config,
            topology=args.topology,
            check_leakage=False,
            skip_leakage_check=True,
            save_report=True,
            output_path=experiments_dir / "runs" / f"isolation_report_{datetime.now():%Y%m%d-%H%M%S}.json",
        )
        if not isolation_report.get("overall_passed", False):
            print("\n[SECURITY BLOCKED] Isolation verification failed; the experiment was not started:\n",
                  file=sys.stderr)
            for line in isolation_report.get("summary", []):
                print(f"  {line}", file=sys.stderr)
            return 3

        experiments_dir.mkdir(parents=True, exist_ok=True)
        marker.write_text(json.dumps({
            "disk": reset["target_disk"],
            "topology": args.topology,
            "started": datetime.now().isoformat(timespec="seconds"),
        }))
        try:
            orchestrator.start_experiment_network(config_path=args.config, topology=args.topology)
        except Exception:
            marker.unlink(missing_ok=True)  # the VM never ran, so its disk holds nothing new
            raise

        print(f"Experiment running in the isolated VM (limit {limit:g} s)...")
        powered_off = orchestrator.wait_for_vm_off(args.config, timeout=limit)
        if not powered_off:
            print(f"The VM did not power off within {limit:g} s; stopping it.", file=sys.stderr)
            orchestrator.stop_experiment_network(config_path=args.config)

        code = sync_report_and_analyse(experiments_dir, reset["target_disk"])
        return code if powered_off else 1

    except Exception as exc:  # noqa: BLE001
        print(f"\nError: {exc}\n", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
