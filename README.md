# Networking Worm

A CS 585 (Computer Networks) project that studies how a **benign**, worm-like infection spreads
across different network topologies, from a flat subnet to segmented, firewalled ones. It also
measures how segmentation contains that spread.

Every experiment runs inside a Fedora Server VM that has **no network interface at all**. Inside
it, nodes run as rootless Podman containers on internal-only networks, as an unprivileged user.
Experiment traffic cannot reach the host, the LAN or the Internet. An "infection" is a protocol
message between cooperating experiment nodes. No code is transferred and nothing is exploited.

## Contents

- [Quick start](#quick-start)
- [Your first topology](#your-first-topology)
- [Architecture](#architecture)
- [Where data lives](#where-data-lives)
- [Documentation](#documentation)
- [Glossary and design decisions](#glossary-and-design-decisions)
- [Project structure](#project-structure)
- [Testing](#testing)
- [Team workflow](#team-workflow)

## Quick start

### Prerequisites

- A Linux host running Fedora, Ubuntu 24.04+ (or a derivative), or CachyOS/Arch
  (experimental), with hardware virtualisation (`/dev/kvm`). What setup changes on each, and how
  to port it to another distribution, is in [docs/host-setup.md](docs/host-setup.md).
- Run everything as your normal user from the repository root, **not** as root. `make setup`
  asks for `sudo` when it needs it.
- `make setup` installs everything else:
  - KVM/QEMU and libvirt
  - the libguestfs tools (`virt-customize`, `virt-copy-out`)
  - Podman
  - matplotlib, the only third-party Python package, which the analysis needs
  - a checksum-verified Fedora base image

### Run an experiment and watch it

```bash
make experiment                     # pick a topology from a list, or create a new one
make replays                        # open the observer UI and replay it
```

On a new machine, `make experiment` first runs `make setup` (uses sudo; it also prompts for a
guest root password) and then `make provision`, which builds the VM. Later runs re-provision on
their own whenever code baked into the VM has changed. One experiment then runs unattended:

1. reset the VM to its gold snapshot
2. verify isolation
3. boot, run and power off
4. copy the results out
5. write the graphs and tables to `./output/<experiment name>/`

To skip the menu, name the topology:

```bash
make experiment TOPOLOGY=segmented          # a folder under containers/topologies/
make experiment TOPOLOGY=path/to/file.toml  # or a path to a topology TOML
```

### Make targets

| Target | What it does | sudo |
| --- | --- | --- |
| `make experiment` | Runs one whole experiment, after setup and provisioning if needed. Variables: `TOPOLOGY=<name or path>`, `AUTO_SETUP=0` (stop with instructions instead of setting up) | only via setup |
| `make replays` | Replays every past experiment in the observer UI (any free loopback port; the address is printed) | no |
| `make setup` | One-time host setup: packages, libvirt, storage permissions, verified base image. Safe to rerun. Variables: `IMAGE_URL`, `IMAGE_SHA256` (verify against Fedora's signed CHECKSUM first) | yes |
| `make check-host` | Read-only: reports whether the host is ready | no |
| `make provision` | Builds the container images, bakes them and the code into the VM disk, and saves the gold snapshot | only via setup |
| `make clear-experiments` | Deletes every experiment from the library. Lists them and asks first (`YES=1` skips the prompt) | no |
| `make clean` | Removes the VM, its disks and snapshot, the base image, and the host Podman images. Asks first (`YES=1`). Refuses while results are still on the VM disk (`FORCE=1` discards them) | yes |
| `make uninstall` | `clean`, then the libvirt units, group membership, the Ubuntu kernel hook, the provisioning network's autostart (only if setup turned it on) and the virtualisation packages | yes |
| `make test` | Unit tests. No VM, containers or sockets | no |
| `make test-local` | Also the loopback integration tests (real nodes on 127.0.0.1) | no |

Neither `clean` nor `uninstall` touches `./experiments` or `./output`. More detail on running,
replaying, naming, comparing and deleting experiments is in
[docs/experiments.md](docs/experiments.md).

## Your first topology

A **topology** describes one experimental setup: its networks, routers, nodes and links, which
**infection** to use, and which nodes start infected. Ten topologies ship in
[containers/topologies/](containers/topologies/). The easiest way to make your own is the
wizard:

1. Run `make experiment` and choose **Create a new topology** (the last entry).
2. Name it, then say how many **networks** it has. For each network, accept the suggested
   subnet, choose how many nodes it has, and choose a link preset (`chain`, `ring`, `star`,
   `mesh`, `random` or `manual`).
3. With two or more networks, add **routers**. Pick the networks each one joins and a firewall
   mode: `filter` (allowed ports only), `allow` (everything), `diode` (one way) or `drop`
   (nothing).
4. Add **cross-network links** between nodes on different networks. Links the routers cannot
   carry are refused.
5. Choose the duration, the infection, the initially infected nodes and whether background
   messages are on.
6. Check the printed TOML and answer **Write?**. It is saved to
   `containers/topologies/<name>/topology.toml` and runs straight away.

Run it again any time with `make experiment TOPOLOGY=<name>`. To write or edit a topology by
hand, and for every setting and validation rule, see the
**[topology tutorial](containers/topologies/README.md)**.

## Architecture

```mermaid
flowchart LR
    subgraph host["Host"]
        make["make experiment"] --> run["run_experiment.py"]
        lib[("experiments/<br/>library.sqlite")]
        out["output/&lt;name&gt;/"]
        replay["make replays<br/>(loopback UI)"]
    end
    subgraph vm["Fedora VM: zero network interfaces"]
        subgraph podman["Rootless Podman, internal networks only"]
            nodes["Nodes<br/>node.py + infection"]
            routers["Routers<br/>firewall modes"]
            obs["Observer<br/>records history"]
        end
    end
    run -- "reset, verify isolation, boot" --> vm
    nodes <-->|links| routers
    nodes -. "activity" .-> obs
    vm -- "power off, then read-only copy of results" --> run
    run --> lib --> replay
    run --> out --> replay
```

The host scripts never talk to the VM over a network, because it has none. They reset it,
verify its isolation, boot it, wait for it to power itself off, and then read the results
straight from its disk. Inside the VM, each node talks only to the nodes it is linked to, and
an observer on every network records what happened. The full picture is in
**[docs/architecture.md](docs/architecture.md)**: the components, the path of one experiment,
the data model, and where each containment guarantee is enforced.

## Where data lives

| Path | What it holds |
| --- | --- |
| `experiments/library.sqlite` | The **library**: every finished experiment, ready to replay |
| `experiments/runs/<timestamp>/` | Each experiment's raw copy from the VM, never overwritten |
| `output/<experiment name>/` | That experiment's graphs (PDF/PNG) and LaTeX/JSON/HTML tables |
| `output/comparisons/<slug>/` | Comparisons of 2–8 experiments chosen in the replay UI |

The analysis output is described in [docs/analysis.md](docs/analysis.md). To remake it:
`python3 -m analysis <experiment-id-or-name> [--force]`.

## Documentation

| Document | Read it to… |
| --- | --- |
| [docs/architecture.md](docs/architecture.md) | Understand the components, the experiment flow, the data model and the containment guarantees |
| [docs/experiments.md](docs/experiments.md) | Run, replay, name, compare and delete experiments; recover results that were not copied out |
| [docs/analysis.md](docs/analysis.md) | Read the graphs and tables, the growth models and comparisons |
| [containers/topologies/README.md](containers/topologies/README.md) | Create topologies with the wizard or by hand (full schema) |
| [infections/CONTRIBUTING.md](infections/CONTRIBUTING.md) | Add a new infection in Python or C |
| [protocol/CONTRIBUTING.md](protocol/CONTRIBUTING.md) | Add a new message type or node message handling |
| [docs/host-setup.md](docs/host-setup.md) | See what `make setup` and `make uninstall` change on each Linux distribution, and port setup to a new one |
| [containment/README.md](containment/README.md) | Host setup, VM configuration and modes, manual operations, troubleshooting |
| [containers/README.md](containers/README.md) | The node and router images and their runtime security rules |
| [tests/README.md](tests/README.md) | Run the tests and find the test for an area |
| [docs/background.md](docs/background.md) | Background on worms and how this project models propagation safely |

## Glossary and design decisions

- **[GLOSSARY.md](GLOSSARY.md)** is the project's vocabulary.
  - It defines what we mean by terms like *experiment*, *topology*, *link*, *infection*,
    *replay*, *library* and *comparison*, and lists words to avoid for each.
  - Use these terms in code, docs, issues and PRs.
  - When a new concept appears or a term is used two ways, settle it there first.
  - It holds definitions only, never implementation details.
- **[docs/adr/](docs/adr/)** holds the Architecture Decision Records.
  - Each is a short note on one decision that would otherwise surprise a reader. Examples:
    why routers own their routes, why the VM signals "finished" by powering off, why
    deleting is the only way to remove an experiment.
  - Each also records the alternatives that were rejected.
  - Read the relevant ADR before changing that area.
  - Add a numbered ADR when a decision is hard to reverse, surprising without context, and
    the result of a real trade-off.

## Project structure

```text
Networking-Worm/
├── Makefile                 # make experiment | replays | setup | provision | test | clean …
├── containment/             # Host-side VM management and isolation
│   ├── config/vm.toml       # The VM configuration (single source of truth)
│   ├── host/                # Setup, preflight, VM lifecycle, isolation audit, results copy-out
│   ├── guest/               # Guest control and the systemd unit that runs each experiment
│   ├── run_experiment.py    # One unattended experiment (what make experiment runs)
│   ├── provision_vm.py      # Build the VM and its gold snapshot (make provision)
│   ├── verify_isolation.py  # Stand-alone isolation verification
│   └── start/stop/reset_network.py   # Manual operations (see containment/README.md)
├── containers/
│   ├── node/                # Node image (also runs the observer)
│   └── topologies/          # One folder per topology, plus manager, picker and wizard
├── node.py                  # A node: links, messaging, infection
├── observer.py              # The observer: runs the experiment, records history, serves the UI
├── observer_ui.html         # Dashboard, replay, analysis panel, comparisons
├── protocol/                # Node-to-node and node-to-observer messaging
├── infections/              # Swappable infections (Python classes and C programs)
├── experiment_library.py    # The library (experiments/library.sqlite)
├── experiment_names.py      # Unique, renamable experiment names
├── replay.py                # make replays
├── analysis/                # Graphs and tables: python3 -m analysis ID_OR_NAME
├── docs/                    # Architecture, guides, ADRs
├── GLOSSARY.md              # Project vocabulary
├── tests/                   # Unit, loopback-integration and UI tests
├── experiments/             # Created at runtime: library and raw copies
└── output/                  # Created at runtime: analysis output
```

## Testing

```bash
make test                       # python3 -m pytest -q: unit tests, no VM/containers/sockets
make test-local                 # also loopback integration tests (127.0.0.1 only)
node --test tests/ui/*.test.cjs # UI tests (Node's built-in runner)
```

All host virtualisation, libvirt and command runners are mocked, so the tests run anywhere,
without KVM or privileges. A passing suite does not prove that a real VM is isolated. Figure
tests are skipped, with the reason shown, when matplotlib is not installed. See
[tests/README.md](tests/README.md).

## Team workflow

1. **One branch per issue**, named `<github-user>/issue<NN>` (for example
   `McConnellNathan/issue54`). Never commit to `main` directly.
2. **Test before a PR**: `make test` (and `node --test tests/ui/*.test.cjs` for UI changes)
   must pass. CI runs both.
3. **Review**: every PR into `main` needs at least one teammate's review.
4. **Merge** with **Squash and merge**, to keep `main`'s history one commit per issue.
5. Use the [glossary](GLOSSARY.md) terms, and add an [ADR](docs/adr/) for any decision that
   meets the bar above.
