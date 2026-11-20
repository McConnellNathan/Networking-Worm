# Networking Worm

Course project for CS 585 (Computer Networks). This repository implements a benign worm propagation study running inside an isolated multi-tiered containment environment.

## Overview

The goal of this project is to model and analyze network worm propagation dynamics under controlled network conditions (flat subnets vs. segmented firewalled topologies) while ensuring experimental traffic is physically incapable of escaping onto physical or campus networks.

### Containment Strategy
1. **Host Hypervisor**: A headless Fedora Server VM running on KVM/QEMU managed by libvirt. In experiment mode, **zero virtual network interfaces** are attached (physically preventing packet egress).
2. **Guest Virtualization**: Inside the VM, experimental nodes run as **rootless Podman** containers under an unprivileged `experiment` user.
3. **Container Nodes**: Each node process runs under non-root credentials (`nodeuser`) on isolated internal virtual bridges without host networking or port publishing.

---

## Quick Start: Run and View an Experiment

```bash
# Run one whole experiment in the isolated VM with no person involved.
# Resets the VM to the gold snapshot, verifies isolation, runs, then copies the results out.
# On a new machine it first runs `make setup` and `make provision`, and it re-provisions
# whenever code baked into the VM has changed (disable both with AUTO_SETUP=0).
make experiment                     # asks which topology under containers/topologies/ to run
make experiment TOPOLOGY=segmented  # or name one (a folder name or a path to a topology TOML)

# Host setup (packages, libvirt, storage, verified base image). Uses sudo.
# Supports Fedora and Ubuntu 24.04+ (and their derivatives); run as your normal user, not root.
# On Ubuntu it also makes /boot/vmlinuz-* readable (libguestfs needs it) and installs a
# kernel hook that keeps future kernels readable.
# No log out is needed afterwards: make activates the new libvirt/kvm groups via sg.
make setup
make check-host                     # read-only: is the host ready?

# Guest provisioning: builds the container images on the host, then bakes Podman, the
# experiment user and the image archive into the VM disk, and saves the gold snapshot.
# Downloads packages. Each experiment boot loads the images from the archive.
make provision

# Replay every past experiment in the observer UI (any free port; the address is printed)
make replays                        # or: python3 replay.py

# Clear the library: delete every experiment (library.sqlite and runs/). Lists what it
# removes and asks first (YES=1 skips the prompt). Keeps ./output/ and any experiment
# still waiting on the VM disk. Refuses while a replay is open.
make clear-experiments

# Undo the setup. Both list what they remove and ask first (YES=1 skips the prompt).
# Neither touches ./experiments.
make clean       # VM domain, VM disks + gold snapshot, base image, host Podman images.
                 # The next `make experiment` sets up and provisions from scratch.
make uninstall   # clean, then libvirt units, libvirt/kvm group membership, the Ubuntu
                 # kernel hook and the virtualization packages (podman and curl are kept)
```

`make clean` refuses while the last experiment's results are still on the VM disk; copy them
out with `python3 containment/run_experiment.py --sync-only`, or discard them with `FORCE=1`.
`make uninstall` cannot know which kernels were unreadable before setup on Ubuntu, so it leaves
their `0644` mode in place.

Experiment data lives in `./experiments/` in the directory you run the commands from. Each
experiment's raw database is kept in `experiments/runs/<timestamp>/` and merged into
`experiments/library.sqlite`. When a run records no experiment (say, a node or link never came
up), that folder also holds `experiment-logs/`: the observer's, every router's and every node's
log, plus `missing.txt` naming any container that left none. Nothing is overwritten. Use `--experiments-dir` (run) and
`--library` (replay) to point somewhere else. Delete one experiment with **Delete** in the
replay UI: its recorded history leaves the library and its raw copy is removed once no other
experiment in the library needs it, while its analysis output in `./output/<name>/` is kept (and
no later experiment takes over that folder). `make clear-experiments` deletes them all. Both are
permanent. There is no live view: in experiment mode
the VM has no network interface, so experiments are viewed by replay only.

A replay stops when you click **Exit** in the UI, press Ctrl-C, or leave it for 5 minutes with no
browser window open (`--idle-exit SECONDS`, `0` = never). It serves the UI on any free port,
prints the address and opens it; `--http-port PORT` pins a fixed port instead.

The host needs the libguestfs tools (`virt-copy-out`, `virt-customize`) and Podman. Every
experiment starts from the gold snapshot, which bakes in `node.py`, `observer.py`,
`experiment_names.py`, `experiment_library.py`, `observer_ui.html`, `protocol/`, `infections/`,
`containers/` and `containment/guest/`. A SHA-256 fingerprint of those files is saved with the
snapshot, and `make experiment` re-provisions automatically (listing what changed) when any of
them differs; with `AUTO_SETUP=0` it stops and asks you to run `make provision`. Topology TOMLs
are uploaded before every boot and host-side code (`containment/host/`, `run_experiment.py`, …)
runs on the host, so editing those needs no re-provision.

### Analysis output

After each experiment, `make experiment` writes LaTeX-ready graphs and tables for it into
`./output/<experiment name>/` (the name made folder-safe) and prints that folder:

| File | What it shows |
| --- | --- |
| `topology.pdf` / `.png` | Nodes clustered by network, routers between clusters, links as lines; colour is final health, initially infected nodes are outlined |
| `infection_curve.pdf` / `.png` | Cumulative infected nodes (and %) over time |
| `traffic.pdf` / `.png` | Background and infection messages sent over time (all zero without background messages) |
| `infection_heatmap.pdf` / `.png` | Each node's state (healthy, infected, offline) over time |
| `growth_models.pdf` / `.png` | The observed cumulative infections against the fitted growth models (see [Growth models](#growth-models)) |
| `summary.tex` | `tabular` table for `\input{}` (needs `\usepackage{booktabs}`): name, ID, topology, nodes, initially infected, final infected count and %, start/end, duration, end reason, time to 50% and 100% infected, best-fitting growth model (`---` if never reached) |
| `summary.json` / `.html` | The same table for the UI; the JSON also has the raw numbers |
| `growth_models.tex` / `.json` / `.html` | One row per growth model: status, equation with its parameters, R² and adjusted R² |
| `manifest.json` | The files above and the `analysis_version` that wrote them |

Files that already exist are kept. To make them again, or for an experiment recorded earlier, run
from the repository root (by ID or exact name):

```bash
python3 -m analysis <experiment-id-or-name> [--force]   # --library PATH, --output-root PATH
```

Output written by an older version of the analysis (an older or missing `analysis_version` in
its `manifest.json`) is rewritten in full the next time it is opened in the replay or made with
that command, so it gains the newer figures and tables. A folder whose manifest names another
experiment is never written into. Neither is a folder whose `manifest.json` cannot be read,
because its owner cannot be checked: delete that folder (or fix the file) to make the output
again.

A failed analysis is reported with that command but does not fail the experiment: its recorded
history is already in the library.

`make replays` shows the same output in an **Analysis** panel under each replay: the figures as
images, the summary table, and download links for the `.pdf` and `.tex` files. An experiment with no
output yet gets it written on first view (a spinner shows meanwhile); without matplotlib the panel
says how to install it. `python3 replay.py --output-dir PATH` reads and writes another output root
(default `./output`). The panel's files come from two read-only, loopback-only routes:
`GET /api/experiments/<id>/analysis` (the manifest plus its folder's `slug`) and
`GET /output/<slug>/<file>`, which serves only files that folder's manifest lists, never a path
with `..`, a `/` inside a segment, or a symlink leading out of the output root.

The analysis needs **matplotlib**, the project's only third-party Python package. `make setup`
installs it (`python3-matplotlib`). To install it on its own:

```bash
sudo dnf install python3-matplotlib                            # Fedora
python3 -m pip install --user matplotlib                       # or with pip, anywhere
```

Without it the experiment still runs and is recorded, and the summary says how to install it.

### Growth models

The `growth_models` figure and table compare how the infection actually spread with four growth
models, fitted by least squares to the experiment's **first infections**: one point (τ_k, k) per
node, the k-th node to be infected at τ_k. Seeded infections (the nodes the start command
infected) are included. The step plot's (0, 0) start point and end-of-experiment padding are not.

| Model | I(τ) | Differential equation | Fitted parameters (p) |
| --- | --- | --- | --- |
| Linear | `a·τ + b` | `dI/dτ = a` | a, b (2) |
| Quadratic | `a·τ² + b·τ + c` | `dI/dτ = 2a·τ + b` | a, b, c (3) |
| Exponential | `a·exp(r·τ)` | `dI/dτ = r·I` | a, r (2) |
| Logistic (SI) | `N / (1 + exp(−r·(τ − τ₀)))` | `dI/dτ = r·I·(1 − I/N)` | N, r, τ₀ (3) |

Assumptions:

- **τ origin**: τ is seconds since the earliest seeded infection, not since the experiment
  started, so start-up time does not count as growth. (With no seeded infection recorded, it
  is the first infection.) The figure draws each model over the observed span, shifted back
  onto the "time since start" axis.
- **Fitted N**: the logistic N is a fitted parameter, so it can settle below or above the
  experiment's node count. The node count only seeds the initial guess.
- **Minimum points**: adjusted R² needs n ≥ p + 2 infections, so 4 for the linear and
  exponential models, and 5 for the quadratic and logistic. A model with fewer is shown as
  *not fitted (needs ≥ k infections)*. So is a model whose infections all happened at the
  same moment, or whose fit is singular or does not converge, with the reason given. A
  model that was not fitted is left out of the plot and the ranking. Every file is still
  written.

How the fits are made (NumPy only, no SciPy): time is normalised, `z = (τ − mean τ) / std τ`,
and every least-squares problem is solved with `numpy.linalg.lstsq`, never by forming the
normal equations or a matrix inverse. The linear and quadratic models are a direct fit. The
exponential and logistic models start from a linearised guess (`ln I` against τ, or
`logit(I/N)` against τ using only the points with 0 < I < N, with N the node count). They are then refined by
Gauss–Newton on the raw counts, with step halving, an iteration cap of 100 and a relative
step tolerance of 10⁻¹⁰. Parameters are reported in original time.

R² and adjusted R² are computed on the raw infection counts:
`R² = 1 − SS_res/SS_tot` and `adj R² = 1 − (1 − R²)(n − 1)/(n − p − 1)`. When every count is
equal (SS_tot = 0), R² is undefined and the model is not ranked. The **best-fitting model**
is the fitted model with the highest adjusted R². A tie goes to the model with fewer
parameters. The figure draws it on top of the others and tags it "best fit".

How to read the `growth_models` figure:

- **Time window**: the x-axis shows only the infection window, from just before the earliest
  seeded infection to the last first infection, with a little padding. The flat tail after
  the last infection is left out (the `infection_curve` figure still shows the whole run).
- **Observed data**: the black step curve, with a point at each first infection. These points
  are what the models are fitted to.
- **Models**: each model has one colour and one line style, shared by the growth figures:
  linear solid, quadratic dashed, exponential dash-dot, logistic dotted. All are drawn at the
  same width and without markers.
- **Legend**: model names and tags only: "best fit", "not fitted" and "exceeds N". The
  equations, adjusted R² and the reasons a model was not fitted are in the growth model table.
- **N**: a thin grey line marks the node count N. Any part of a fitted curve above it is
  physically impossible. It is drawn faded in the model's own line style, never clamped, and
  the model's legend entry says "exceeds N". The y-axis stops at 1.5 N, and a curve cut there
  is marked with ▲.
- **Residuals**: the lower panel shows observed − predicted, in nodes, at each first infection
  for each fitted model, with a zero line. A good fit stays close to zero with no pattern; a
  model that is above then below then above again is the wrong shape for the data.

New metrics in `summary.json` → `metrics`. A value that is undefined is `null`, never `NaN`
or `Infinity`:

| Key | Meaning |
| --- | --- |
| `best_growth_model` | `linear`, `quadratic`, `exponential`, `logistic` or `null` |
| `growth.<model>.status` | `fitted` or `not fitted` |
| `growth.<model>.reason` | Why it was not fitted, or `null` |
| `growth.<model>.parameters` | The fitted parameters in original time (`a`, `b`, `c`, `r`, `N`, `tau0`) |
| `growth.<model>.r2`, `.adj_r2` | R² and adjusted R² on raw counts |

A good fit describes the observed curve. It does not show that the model's mechanism is how
the worm spread.

### Experiment comparisons

A comparison shows how propagation grew across two to eight experiments. In `make replays`,
tick the experiments on the dashboard and press **Compare selected**. The button is enabled
only with 2–8 ticked; eight is about as many colours as stay distinguishable. The comparison
view shows a table, then the chart, then every file as a download. **Back** returns to the
dashboard with the selection kept.

The `growth_comparison` chart draws each experiment's own **best-fitting model** (the one its
growth model table ranks first; nothing is fitted again):

- **Aligned at the seed**: x is τ, seconds since that experiment's earliest seeded infection.
- **% of nodes**: y is the percentage of that experiment's node count, with a grey line at 100 %.
- **Colour** is the experiment. **Line style** is the model, as in `growth_models`.
- Each curve covers only its experiment's observed span, with no extrapolation, and its
  observed first infections are faint points behind it.
- An experiment with no fitted model is drawn as points only, labelled "<name> — not fitted".
  The table says why.
- A curve above 100 % is drawn faded there, never clamped, and its legend entry says
  "exceeds N". The y-axis stops at 150 %, and a curve cut there is marked with ▲.

The `comparison` table has one row per experiment: name, topology, nodes, best-fitting model
(or "not fitted: <reason>"), its equation in nodes as fitted, adjusted R², final % infected,
and the **average infection time** (the mean gap between first infections, from the last
seeded infection on). An undefined value is `---` in LaTeX, `—` in the UI and `null` in the
JSON's `metrics`, never `NaN` or `Infinity`.

There is **no common observation time**: each experiment is compared over its whole observed
span.

Files go to `./output/comparisons/<slug>/`, where the slug is built from the sorted experiment
names, so the same selection in any order gives the same folder:

| File | What it holds |
| --- | --- |
| `growth_comparison.pdf` / `.png` | The chart |
| `comparison.tex` | The table as a `tabular` (needs `\usepackage{booktabs}`) |
| `comparison.json` / `.html` | The same table for the UI; the JSON's `metrics.experiments` has the raw numbers |
| `manifest.json` | Each experiment's run ID and name, the files above and the `analysis_version` |

A folder is reused while its experiments and `analysis_version` match. Output from an older
version is rewritten. A folder held by another set of experiments is refused and left as it
is. Renaming an experiment gives its later comparisons a new folder and leaves the old one
alone.

### Describing an experiment

Experiment settings live under `[topology]` in `containers/topologies/<name>/topology.toml`:

```toml
[topology]
name = "flat"
links = [["node-a", "node-b"], ["node-b", "node-c"]]   # two-way; no link, no connection
infection = "flood"                                     # none | flood | flood-c
initial_infected = ["node-a"]                           # infected when the experiment starts
duration = 60                                           # seconds; ends earlier if all are infected
join_timeout = 60                                       # abort if a node or link is missing by then
port = 5000                                             # the port every node listens on
```

A link is rejected when the topology is loaded if its two nodes cannot reach each other: they must
share a network, or be joined by routers that each pass the node port (`diode` and `drop` routers block).

While an experiment runs, each node also sends **background messages** (benign office-chat text,
see `protocol/background.py`) to a random connected linked node as soon as the experiment starts, then every 0.5–2 seconds. They use the
existing peer connections, never change health, and appear in the replay timeline as
`sent`/`received` activity with `kind = "background"`. A topology may override the defaults:

```toml
[topology.background_messages]
enabled = true        # false sends none
min_interval = 2      # seconds; 0 < min_interval <= max_interval
max_interval = 8
```

An infected node spreads only after the observer has acknowledged saving its infected state
(`state_ack`), so a replay never shows a node infected by one still recorded as healthy. Each
infected state records `infected_by`, and the experiment summary lists who infected whom.

### Adding an infection

An infection decides what a node does when it becomes infected. See [infections/](infections/).

- **Python**: write a class with `on_infected(self, node)` and add it to `_REGISTRY` in
  `infections/__init__.py`. It may call `node.connected_peer_ids()` and `node.send_infection(peer_id)`.
- **C**: add `infections/<name>.c` and a registry entry `ProcessInfection([binary("<name>")])`.
  The program reads `infected`, `peer <name>` lines and `go` on stdin, and prints `infect <name>`
  on stdout. It must not open sockets; the node does the sending. `infections/flood.c` is the reference.

Vocabulary is defined in [GLOSSARY.md](GLOSSARY.md); design decisions are in [docs/adr/](docs/adr/).

---

## Containment Testbed: Manual Operations

Experiment lifecycle operations are run using the orchestrator scripts in `containment/`:

```bash
# 1. Start the testbed (runs preflight, verifies 0-NIC isolation, starts VM and internal topology)
python3 containment/start_network.py

# Launch with a segmented topology (two subnets connected by a boundary router)
python3 containment/start_network.py --topology segmented

# Check testbed status (VM state, 0-NIC isolation verification, active topology)
python3 containment/start_network.py --status

# Stop the testbed (graceful ACPI shutdown with automatic forced fallback)
python3 containment/stop_network.py

# Emergency force-stop immediately
python3 containment/stop_network.py --now

# Reset the testbed (archives run logs to experiments/runs/<timestamp>/ and restores gold snapshot)
python3 containment/reset_network.py

# First-time setup: automatically provision a fresh VM image offline
python3 containment/start_network.py --auto-provision
```

For full setup instructions, base image verification, and troubleshooting, see [containment/README.md](containment/README.md).

---

## Project Structure

```text
Networking-Worm/
├── containment/            # Host-side virtualization and containment management
│   ├── config/             # VM configuration (vm.toml)
│   ├── host/               # Hypervisor automation, preflight checks, isolation verifiers
│   ├── guest/              # Guest-side systemd units and containment scripts
│   ├── run_experiment.py   # One unattended experiment: reset, verify, run, copy results out
│   ├── start_network.py    # Main entry point to verify isolation and launch VM
│   ├── stop_network.py     # Shutdown entry point
│   └── reset_network.py    # Log archiving and clean snapshot reset
│
├── containers/             # Container definitions and network topologies
│   ├── node/               # Experiment node image (Alpine + Python3 diagnostic tools)
│   └── topologies/         # Topology configurations (flat and segmented)
│
├── node.py, observer.py    # Messaging node and observer (baked into the node image)
├── protocol/               # Node-to-node and node-to-observer messaging
├── infections/             # Swappable infections (Python classes and C programs)
├── replay.py               # Replay every past experiment in the observer UI
├── analysis/               # Per-experiment graphs and tables: python3 -m analysis ID_OR_NAME
├── Makefile                # Thin wrapper: make experiment | replays | test | clean
│
├── tests/                  # Unit and integration test suite
│
└── experiments/            # Experiment run logs and telemetry (created at runtime)
```

---

## Testing

Run the full unit test suite from the repository root:

```bash
make test          # python3 -m pytest -q
make test-local    # also the loopback tests: real nodes and an observer on 127.0.0.1 only
```

All host virtualization, libvirt connections, and command runners are safely mocked, so tests can run in any environment without KVM access or privileged permissions.

The analysis-output tests that draw figures are skipped, with the reason shown, when matplotlib
is not installed (`python3 -m pip install --user matplotlib`).

---

## Team Workflow

We use feature branches and Pull Requests to coordinate changes:

1. **Branch Naming**: `feature/<issue>-description`, `bugfix/<issue>-description`, `test/<issue>-description`.
2. **Local Testing**: Verify `python3 -m unittest discover -s tests` passes before opening a PR.
3. **Code Reviews**: All PRs into `main` require at least one teammate review.
4. **Merge Method**: Use **Squash and merge** to keep history on `main` clean.
