# Architecture

How the parts of Networking-Worm fit together. The page covers what runs where, the path of one
experiment, where its data goes, and where each containment guarantee is enforced. Terms in
**bold** are defined in [GLOSSARY.md](../GLOSSARY.md). The reasons behind the less obvious
choices are in [docs/adr/](adr/).

## Components

```mermaid
flowchart TB
    subgraph host["Host machine (Fedora / Ubuntu / CachyOS-Arch, experimental)"]
        make["make targets"]
        scripts["Host scripts<br/>containment/run_experiment.py<br/>containment/host/*"]
        images["Host Podman<br/>builds the container images"]
        lib[("experiments/library.sqlite")]
        out["output/&lt;name&gt;/<br/>analysis output"]
        replay["replay.py<br/>observer UI on loopback"]
    end

    subgraph vm["Fedora Server VM (KVM/libvirt), zero network interfaces"]
        guest["containment-experiment.service<br/>guest-control run-experiment"]
        subgraph podman["Rootless Podman, user 'experiment'"]
            manager["Topology manager<br/>containers/topologies/manager.py"]
            subgraph netA["Network A (internal)"]
                n1["Node<br/>node.py"]
                n2["Node<br/>node.py"]
            end
            subgraph netB["Network B (internal)"]
                n3["Node<br/>node.py"]
            end
            router["Router<br/>firewall mode"]
            obs["Observer<br/>observer.py, .250 on every network"]
            vmdb[("Observer database")]
        end
    end

    make --> scripts
    scripts -- "provision: bake code and image archive" --> vm
    images -. "image archive" .-> scripts
    scripts -- "reset, verify isolation, boot" --> guest
    guest --> manager
    manager --> n1 & n2 & n3 & router & obs
    n1 <-->|link| n2
    n2 <-->|"link, via router"| router
    router <--> n3
    obs --- n1 & n2 & n3
    obs --> vmdb
    vmdb -- "virt-copy-out (read-only), after power-off" --> scripts
    scripts -- "merge" --> lib
    scripts -- "analyse" --> out
    lib --> replay
    out --> replay
```

| Component | Where it runs | Code | Role |
| --- | --- | --- | --- |
| `make` targets | Host | [Makefile](../Makefile) | Thin wrapper over the Python scripts |
| Host scripts | Host | [containment/](../containment/), [containment/host/](../containment/host/) | Set up the host, provision the VM, reset, verify isolation, boot, copy results out |
| VM | KVM/libvirt on the host | [containment/config/vm.toml](../containment/config/vm.toml) | Holds everything an experiment runs. Has no network interface in experiment mode |
| Guest control | VM, as a systemd unit | [containment/guest/](../containment/guest/) | At boot: re-check isolation, load the images, run the topology, power off |
| Topology manager | VM, under rootless Podman | [containers/topologies/manager.py](../containers/topologies/manager.py) | Validates a **topology**, creates its networks and containers, runs the experiment, removes everything |
| **Node** | One container each | [node.py](../node.py), [protocol/](../protocol/), [infections/](../infections/) | Exchanges messages with its **linked** nodes; runs the topology's **infection** when infected |
| **Router** | One container each | [containers/topologies/segmented/router/](../containers/topologies/segmented/router/) | Joins networks and forwards between them according to its firewall mode |
| **Observer** | One container, on every network | [observer.py](../observer.py) | Starts and ends the experiment, acknowledges state, records the history. Never forwards traffic |
| **Library** and analysis | Host | [experiment_library.py](../experiment_library.py), [analysis/](../analysis/) | Merged history of every experiment, and its graphs and tables |
| **Replay** UI | Host, loopback only | [replay.py](../replay.py), [observer_ui.html](../observer_ui.html) | The only way to view an experiment |

## One experiment, end to end

`make experiment` ends in `main()` of
[containment/run_experiment.py](../containment/run_experiment.py). Every step fails closed: if
one fails, the later steps do not run.

```mermaid
sequenceDiagram
    autonumber
    actor User
    participant Host as run_experiment.py (host)
    participant VM as VM (no NIC)
    participant Guest as guest-control (in VM)
    participant Mgr as Topology manager + containers

    User->>Host: make experiment, optionally TOPOLOGY=...
    Host->>Host: require_tools(), choose_topology() or --topology
    Host->>Host: manager.load_topology() validates before the VM is touched
    Host->>VM: reset_experiment_network() restores the gold snapshot
    Host->>VM: verify_isolation() (exit 3 on failure)
    Host->>Host: write the unsynced marker
    Host->>VM: start_experiment_network() boots with the topology uploaded
    VM->>Guest: containment-experiment.service
    Guest->>Guest: check-experiment-mode (fail-closed isolation gate)
    Guest->>Mgr: load image archive, then manager.py run (topology)
    Mgr->>Mgr: networks and containers up, observer starts the experiment
    Mgr->>Mgr: experiment ends (duration, or everyone infected), all removed
    Guest->>VM: power off (on every path)
    Host->>Host: wait_for_vm_off(join_timeout + duration + boot margin)
    Host->>VM: copy_out() reads the database from the stopped disk
    Host->>Host: merge_into_library(), clear the unsynced marker
    Host->>Host: report() prints the summary
    Host->>Host: analyse() writes output/(experiment name)/
    Host-->>User: "Next: run 'make replays'"
```

Power-off is the host's only "finished" signal. The VM has no network, so there is no other
channel ([ADR 0003](adr/0003-unattended-experiments-power-off-signal.md)). If the VM is still
running when the time limit passes, the host stops it and reports a failure.

The unsynced marker means that results still on the VM disk are never lost silently. While it
exists, the next run refuses to reset the VM (see
[experiments.md](experiments.md#when-results-were-not-copied-out)).

## Provisioning and the gold snapshot

`make provision` ([containment/provision_vm.py](../containment/provision_vm.py)) builds the
container images **on the host** and saves them as one archive
([ADR 0004](adr/0004-images-built-on-host-loaded-at-each-experiment-boot.md)). It then uses
`virt-customize` to bake these into the VM disk:

- Podman
- the `experiment` user
- the image archive
- the messaging code
- the guest unit

The result is saved as the **gold snapshot** that every experiment starts from. The VM itself
never gets a network interface during provisioning; only the temporary libguestfs appliance
downloads packages.

A SHA-256 fingerprint of everything baked in is saved next to the snapshot. That covers:

- `node.py`, `observer.py`, `experiment_names.py`, `experiment_library.py`, `observer_ui.html`
- `protocol/`, `infections/`, `containers/`, `containment/guest/`

When any of those change, `make experiment` re-provisions first. Topology TOMLs are uploaded
before every boot, and host-side code runs on the host, so editing either needs no
re-provision.

## Inside an experiment

- **Links gate every connection.** A node dials and admits only the nodes it is linked to in
  `[topology] links`. Two nodes without a link never connect, in either direction.
- **The observer runs the clock.** It starts the experiment once every node and link is up,
  infects the **initial infected nodes**, and ends the experiment after `duration` seconds or
  when every node is infected. If a node or link is still missing after `join_timeout`, the
  run is aborted.
- **Infection** is the topology's named behaviour that runs when a node becomes infected
  ([infections/CONTRIBUTING.md](../infections/CONTRIBUTING.md)). An infected node spreads only
  after the observer has acknowledged saving its infected state (`state_ack`). So a replay
  never shows a node infected by one still recorded as healthy. Each infected state records
  `infected_by`.
- **Background messages** are benign text that each node sends to a random linked node every
  0.5–2 seconds, unless the topology overrides the interval. They use the same peer connections
  as infections but never change health. They exist so that infection traffic is not the only
  traffic ([protocol/CONTRIBUTING.md](../protocol/CONTRIBUTING.md)).

## Data model

```mermaid
flowchart LR
    vmdb[("Observer database<br/>inside the VM")] -- "copy_out()" --> raw[("experiments/runs/&lt;timestamp&gt;/<br/>raw copy, never overwritten")]
    raw -- "merge_into_library()" --> lib[("experiments/library.sqlite<br/>the library")]
    lib --- names["experiment_names table<br/>unique, renamable names"]
    lib -- "analysis.generate()" --> out["output/&lt;name&gt;/<br/>figures, tables, manifest.json"]
    lib -- "analysis.compare()" --> cmp["output/comparisons/&lt;slug&gt;/"]
    lib --> replay["replay.py"]
    out --> replay
    cmp --> replay
```

- The **merge** only ever inserts recorded experiments.
- **Experiment names** are editable, so they live in their own table, which the merge never
  copies ([ADR 0005](adr/0005-experiment-names-live-outside-the-merged-tables.md)).
- The name also names the output folder.
- **Deleting an experiment** is the only way anything leaves the library
  ([ADR 0006](adr/0006-deletion-is-the-only-removal-from-the-library.md)).
- See [experiments.md](experiments.md) for the file layout and [analysis.md](analysis.md) for
  the outputs.

## Containment guarantees

Experiment traffic must never leave the VM. Each layer below holds on its own, and every check
fails closed: when isolation cannot be verified, nothing runs.

| Guarantee | Enforced by |
| --- | --- |
| The VM has **zero network interfaces** in experiment mode: no NIC, no NAT, no bridge, no default route | libvirt domain XML; audited by `containment/host/isolation.py` (`verify_domain_isolation`) before every boot |
| Isolation is verified on the host before boot, and the result is saved | `containment/verify_isolation.py`, called from `run_experiment.py`. Exit 3 stops the run |
| Isolation is checked again inside the guest before any container starts | `guest-control check-experiment-mode` (`ExecStartPre` of `containment-experiment.service`) and `run_experiment()` in `containment/guest/guest_control.py` |
| Containers run under **rootless** Podman as the unprivileged `experiment` user, with processes as `nodeuser` | Guest provisioning; `containers/node/Containerfile` |
| Every topology network is `internal` and private. No host networking, no published ports, no `--privileged` | `validate_topology()` in `containers/topologies/manager.py`, run when a topology is loaded |
| Nodes talk only over declared links, and every link must be routable through the routers' firewall modes | Link checks in `validate_topology()`; nodes admit only linked peers |
| The observer never forwards traffic, has no `NET_ADMIN` or IP forwarding, and its control API stays on loopback inside its container | Topology manager; [ADR 0002](adr/0002-multi-homed-observer.md) |
| Results leave the VM only by reading its stopped disk | `virt-copy-out` in `containment/host/results.py` (`copy_out`) |
| Replay and analysis routes are loopback-only and serve only files the manifest lists | `replay.py` / `observer.py` routes |

Unit tests mock all of this. A passing test suite does not prove that a real VM is isolated;
only `verify_isolation.py` on the real host checks that.

## Further reading

- [GLOSSARY.md](../GLOSSARY.md) defines the project's vocabulary.
- [docs/adr/](adr/) records the design decisions and the alternatives considered.
- [containment/README.md](../containment/README.md) covers host setup, VM modes, manual
  operations and troubleshooting.
- [containers/README.md](../containers/README.md) covers the container images and runtime rules.
- [containers/topologies/README.md](../containers/topologies/README.md) covers writing topologies.
