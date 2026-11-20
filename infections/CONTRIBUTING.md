# Contributing an infection

An **infection** is the named, swappable behaviour that decides what a node does at the moment
it becomes infected (see [GLOSSARY.md](../GLOSSARY.md)). A topology chooses one with
`infection = "<name>"`. This guide covers adding a new one, as a Python class or as a C
program, and wiring it into the rest of the system.

## Rules first

These come from [AGENTS.md](../AGENTS.md) and are not negotiable. A change that breaks one will
not be merged.

- **Only along declared links.** An infection may send only to the peers the node gives it,
  which are its linked nodes in the topology. No scanning, no address guessing, no other
  targets.
- **The node does all networking.** An infection never opens sockets. A Python infection calls
  the node's methods; a C program only reads stdin and writes stdout.
- **No code moves.** An infection message changes a health flag. It never carries an
  executable, a script, a file or a local path. Do not add artifact transfer or execution.
- **Nothing harmful.** No exploitation, credential access, persistence, or actions outside the
  experiment.
- **The observer gets activity only.** Never send compiled files, transfer chunks or local
  artifact paths to the observer.
- **Spread after the acknowledgement.** An infected node spreads only after the observer has
  acknowledged saving its infected state (`state_ack`). The node enforces this; do not work
  around it.
- **Deterministic and measurable where practical.** Experiments are compared by their growth
  curves, so avoid hidden randomness and wall-clock dependencies that make runs incomparable.

## How it fits together

```mermaid
flowchart LR
    toml["topology.toml<br/>infection = &quot;name&quot;"] --> mgr["manager.py<br/>validate_topology()"]
    reg["infections/__init__.py<br/>_REGISTRY → NAMES"] --> mgr
    reg --> wiz["wizard.py<br/>offers NAMES"]
    mgr -- "node.py --infection name" --> node["node.py"]
    node -- "on infected" --> inf["Your infection"]
    inf -- "send_infection(peer)" --> node
```

- The registry in `infections/__init__.py` is the single source of names. Both the topology
  manager (`containers/topologies/manager.py`) and the wizard (`containers/topologies/wizard.py`)
  import `NAMES` from it.
- A topology naming an unregistered infection fails validation with
  `unknown infection '<name>'; available: ...`.
- The wizard's infection question lists every registered name automatically.
- The manager starts each node with `--infection <name>`, taken from the topology.

## Adding a Python infection

1. Write a class with an `on_infected(self, node)` method, in a new module under
   `infections/`. Use [`flood.py`](flood.py) as the reference and [`none.py`](none.py) as the
   smallest example.
2. Inside `on_infected`, use only these two node methods:
   - `node.connected_peer_ids()` lists the linked peers that are connected right now.
   - `node.send_infection(peer_id)` asks the node to infect one of them. The node does the
     sending.
3. Register it: add an entry for your name to `_REGISTRY` in
   [`__init__.py`](__init__.py). Copy the form of the existing `flood` entry.

```python
# infections/every_other.py — illustrative only
class EveryOther:
    """Infect every second connected peer, in a stable order."""

    def on_infected(self, node):
        for peer_id in sorted(node.connected_peer_ids())[::2]:
            node.send_infection(peer_id)
```

## Adding a C infection

A C infection is a small program that the node runs as a child process and talks to over
stdin and stdout. It has no network access of its own.

1. Add `infections/<name>.c`. Use [`flood.c`](flood.c) as the reference.
2. Follow the line protocol:

   | Direction | Line | Meaning |
   | --- | --- | --- |
   | node → program (stdin) | `infected` | This node has just become infected |
   | node → program (stdin) | `peer <name>` | One connected linked peer (one line each) |
   | node → program (stdin) | `go` | The peer list is complete; decide now |
   | program → node (stdout) | `infect <name>` | Ask the node to infect that peer |

   Print only names you received in `peer` lines; the node is the one that sends. Flush stdout
   after each line.
3. Register it: add `ProcessInfection([binary("<name>")])` to `_REGISTRY` in
   [`__init__.py`](__init__.py), under the name topologies will use (`flood.c` is registered
   as `flood-c`, the name topologies use).
4. Nothing else needs wiring for the build. The build stage of
   [`containers/node/Containerfile`](../containers/node/Containerfile) compiles **every**
   `infections/*.c` with `cc -O2 -Wall -Werror -static` into `infections/bin/<name>` in the
   image, which is what `binary("<name>")` names. Any warning fails the build, so compile it
   locally with the same flags first. The running image contains no compiler.

## Getting it into an experiment

1. **Use it in a topology:** set `infection = "<name>"` in a `topology.toml`, or pick it in
   the wizard ([containers/topologies/README.md](../containers/topologies/README.md)).
2. **No manual re-provisioning is needed.** `infections/` is part of the VM's provisioning
   fingerprint, so the next `make experiment` sees the change, rebuilds the images and
   re-provisions the VM before it runs. `python3 containment/provision_vm.py --check` shows
   whether the snapshot is stale and which files changed.
3. **Validate the topology without a VM:**
   `python3 containers/topologies/manager.py run <topology> --dry-run`. The node commands
   should show `--infection <name>`.

## Testing

Unit tests run in the devcontainer with no VM, containers or sockets. Write the test first,
watch it fail for the right reason, then implement.

| What | Where |
| --- | --- |
| Infection registry and behaviour | `tests/unit/test_infection*.py`: follow the existing `flood` tests |
| Topologies naming an infection | [`tests/test_topologies.py`](../tests/test_topologies.py) |
| The wizard's infection question | [`tests/test_topology_wizard.py`](../tests/test_topology_wizard.py) |
| The node image and its build stages | [`tests/test_containerfile.py`](../tests/test_containerfile.py) |
| Real nodes on loopback (opt-in) | `tests/integration/test_infection_handshake.py` and the other `tests/integration/` tests |

```bash
make test         # unit tests
make test-local   # also the loopback integration tests (127.0.0.1 only)
```

## Checklist

- [ ] The infection sends only to peers from `connected_peer_ids()` or `peer` lines.
- [ ] It opens no sockets and transfers no code or files.
- [ ] It is registered in `_REGISTRY` under the name topologies use.
- [ ] (C) The node image's build stage compiles it.
- [ ] Tests cover its choice of peers, including zero peers.
- [ ] `make test` passes.
- [ ] A topology using it passes `manager.py run <topology> --dry-run`.
