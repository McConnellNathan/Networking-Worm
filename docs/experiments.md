# Running and replaying experiments

How to run an **experiment**, where its data goes, and how to view it again by **replay**.
Terms are defined in [GLOSSARY.md](../GLOSSARY.md). The README's
[quick start](../README.md#quick-start) covers first-time setup.

Run every command here from the repository root, on the host.

## Running an experiment

```bash
make experiment                     # asks which topology to run, or offers to create one
make experiment TOPOLOGY=segmented  # a folder name under containers/topologies/ ...
make experiment TOPOLOGY=path/to/topology.toml   # ... or a path to a topology TOML
```

`make experiment` runs `python3 containment/run_experiment.py`, after `make setup` and
`make provision` if the host or the VM needs them (`AUTO_SETUP=0` stops with instructions
instead). With no topology given, a terminal gets a numbered list of every valid topology
plus **Create a new topology**, which starts the
[topology wizard](../containers/topologies/README.md#creating-a-topology-with-the-wizard).
Without a terminal (a pipe or CI) the list is printed and the command exits with code 2.

One experiment runs unattended:

1. The topology is loaded and validated before the VM is touched.
2. The VM is reset to its gold snapshot.
3. Isolation is verified. A failure stops here (exit code 3).
4. The VM boots with no network interface, runs the topology and powers itself off.
5. The results are copied out of the stopped VM disk (read-only) and merged into the library.
6. The analysis output is written to `./output/<experiment name>/`.

The host waits `join_timeout + duration + --boot-margin` seconds (boot margin 300 by
default) for the VM to power off, then stops it and reports a failure.
[docs/architecture.md](architecture.md#one-experiment-end-to-end) traces each step to its
code.

The command exits non-zero when isolation verification fails, when the VM does not power off
in time, or when no experiment was recorded. A failed analysis is reported but does not fail
the experiment.

### When results were not copied out

If copying out the previous experiment's results failed, `run_experiment.py` refuses to reset
the VM, because a reset would lose them:

```bash
python3 containment/run_experiment.py --sync-only          # copy them out now
python3 containment/run_experiment.py --discard-unsynced   # or reset anyway and lose them
```

`make clean` refuses for the same reason. Pass `FORCE=1` to discard the results.

### All `run_experiment.py` options

| Option | Meaning |
| --- | --- |
| `--topology NAME_OR_PATH` | Topology to run. Omit it to choose from a list |
| `--config PATH` | VM configuration (default `containment/config/vm.toml`) |
| `--experiments-dir DIR` | Where results go (default `./experiments`) |
| `--boot-margin SECONDS` | Extra time allowed for VM boot and power-off |
| `--sync-only` | Only copy out the previous experiment's results; do not touch the VM |
| `--discard-unsynced` | Reset the VM even though the previous results were never copied out |

## Where data lives

Paths are relative to the directory you run the commands from.

| Path | What it holds |
| --- | --- |
| `experiments/library.sqlite` | The **library**: every finished experiment's recorded history, merged |
| `experiments/runs/<timestamp>/` | Each experiment's raw database as copied out of the VM. Never overwritten |
| `experiments/runs/<timestamp>/experiment-logs/` | Only when a run recorded no experiment (say, a node or link never came up): the observer's, every router's and every node's log, plus `missing.txt` naming any container that left none |
| `experiments/runs/isolation_report_<timestamp>.json` | The isolation verification report for each run |
| `output/<experiment name>/` | That experiment's [analysis output](analysis.md) |
| `output/comparisons/<slug>/` | [Comparison](analysis.md#experiment-comparisons) output |

Use `--experiments-dir` (run) and `--library` / `--output-dir` (replay) to point elsewhere.

## Replay

```bash
make replays          # or: python3 replay.py
```

There is no live view. In experiment mode the VM has no network interface, so an experiment is
viewed only by replay, after it has finished. `make replays` serves the observer UI on any free
loopback port, prints the address and opens it in the browser. The **dashboard** lists the
library, newest first. Opening an experiment starts its replay, with its **analysis panel**
underneath.

A replay stops when you click **Exit** in the UI, press Ctrl-C, or leave it for 5 minutes with
no browser window open.

| `replay.py` option | Meaning |
| --- | --- |
| `--library PATH` | Library to read (default `./experiments/library.sqlite`) |
| `--http-port PORT` | Fixed UI port (default 0 = any free port) |
| `--idle-exit SECONDS` | Exit after this long with no UI open (default 300; 0 = never) |
| `--output-dir PATH` | Analysis output root (default `./output`) |
| `--no-open-ui` | Do not open the browser |

## Naming, comparing and deleting experiments

- **Experiment names**: each experiment gets a unique name, by default its topology and start
  time. Rename it inline on the dashboard. The experiment ID never changes. The name also names
  the analysis output folder, so no two names may share one, and no name may use the reserved
  folder `comparisons`.
- **Comparisons**: tick two to eight experiments on the dashboard and press
  **Compare selected**. See [analysis.md](analysis.md#experiment-comparisons).
- **Deleting an experiment**: press **Delete** in the replay UI. Its recorded history leaves the
  library, and its raw copy in `experiments/runs/` is removed once no other experiment needs it.
  Its analysis output in `./output/<name>/` is kept, and no later experiment takes over that
  folder. See [ADR 0006](adr/0006-deletion-is-the-only-removal-from-the-library.md).
- **Clearing the library**: `make clear-experiments` deletes every experiment
  (`library.sqlite` and `runs/`). It lists them and asks first (`YES=1` skips the prompt). It
  keeps `./output/` and any experiment still waiting on the VM disk, and it refuses while a
  replay is open.

Deleting and clearing are permanent.

## Remaking analysis output

```bash
python3 -m analysis <experiment-id-or-name> [--force]   # --library PATH, --output-root PATH
```

See [analysis.md](analysis.md#per-experiment-output) for what is written and when it is
rewritten.
