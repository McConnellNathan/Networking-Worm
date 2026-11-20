# Contributing to the messaging protocol

`protocol/` holds the messaging between **nodes** and between nodes and the **observer**. This
guide covers the rules every message must follow, the message kinds that exist today, and how
to add a new message or special handling on a node. Terms are defined in
[GLOSSARY.md](../GLOSSARY.md).

> **Status:** the sections marked **TODO (maintainer)** still need writing by someone who knows
> the protocol code. Each lists the questions it must answer. Please fill them in rather than
> guessing; a wrong recipe here is worse than none.

## Rules first

These come from [AGENTS.md](../AGENTS.md). A change that breaks one will not be merged.

- **Links gate every connection.** A node dials and admits only the nodes it is linked to in
  the topology (`--peer` / `--allow-node-id`, set by the topology manager). A new message must
  travel over those existing peer connections, never over a new socket to an address that is
  not a linked node.
- **No code moves.** Messages carry data, never executables, scripts, files or local paths.
  Real artifact transfer and execution stay disabled. Tests use synthetic bytes and mocked
  launches.
- **The observer gets activity only.** Never send compiled files, transfer chunks or local
  artifact paths to the observer.
- **No new listeners outside the experiment network.** Observer control stays on loopback
  inside its container. Replay and analysis routes stay loopback-only.
- **Fail closed.** A malformed or unexpected message is rejected, not guessed at.

## What exists today

| Message kind | Purpose | Changes health? | Shown in replay |
| --- | --- | --- | --- |
| Infection | Sent by a node's **infection** to a linked node to infect it | Yes | As infection activity, with `infected_by` recorded |
| **Background message** | Benign office-chat text between linked nodes ([`background.py`](background.py)) | No | As `sent` / `received` activity with `kind = "background"` |
| State reports and `state_ack` | A node reports its state; the observer acknowledges once it has saved it | No (it records health) | As the node's health over time |

Two behaviours a new message must not break:

- **`state_ack` ordering.** An infected node spreads only after the observer has acknowledged
  saving its infected state. So a replay never shows a node infected by one still recorded as
  healthy.
- **Background messages** use the same peer connections as infections. They start as soon as
  the experiment starts, then repeat every 0.5–2 seconds (configurable per topology under
  `[topology.background_messages]`). They exist so that infection traffic is not the only
  traffic on the wire.

## Module map

| Module | Responsibility (from its name and the tests; confirm before relying on it) |
| --- | --- |
| [`messages.py`](messages.py) | Message records and their encoding |
| [`framing.py`](framing.py) | Framing messages on a stream, with size limits |
| [`validation.py`](validation.py) | Rejecting malformed messages |
| [`transport.py`](transport.py) | Peer connections |
| [`server.py`](server.py), [`client.py`](client.py) | The listening and dialling sides of a node |
| [`activity.py`](activity.py) | Activity records reported to the observer |
| [`observer_client.py`](observer_client.py) | A node's connection to the observer |
| [`background.py`](background.py) | Background message text and timing |
| [`artifacts.py`](artifacts.py), [`executor.py`](executor.py) | Controller-gated artifact machinery. Disabled for real transfer; tests only |
| [`examples.py`](examples.py) | Example usage |

## Defining a new message type

**TODO (maintainer).** Write the step-by-step recipe. It should answer:

- Where is a message type declared (the type name and its fields), and what makes it immutable?
- What does validation need: field types, size limits, a version number?
- Does framing or protocol-version negotiation need to change?
- Is there a list of allowed message types that must be extended, and where?
- How is the new type kept away from the artifact paths and from the observer, unless it is
  meant to be reported?

## Handling a message on a node

**TODO (maintainer).** Describe where a node dispatches an incoming message by type. It should
answer:

- Which function in `node.py` or `protocol/` receives a decoded message, and how does it pick
  a handler (a table or an `if` chain)?
- How does a handler reply, and how does it reject a message?
- How does a handler record activity for the observer and the replay?
- How does a handler interact with `state_ack` and the node's health?
- What happens to a message of an unknown type?

## Recording and replaying a new message

**TODO (maintainer).** Describe what the observer and the UI need. It should answer:

- How does the observer store activity of a new kind, and does the library merge need to know?
- What does `observer_ui.html` need in order to label it in the event log
  (see `tests/ui/activity_labels.test.cjs`)?
- Does the analysis count it? Background traffic, for example, is plotted in `traffic.pdf`.

## Getting a change into an experiment

`protocol/`, `node.py` and `observer.py` are baked into the VM. They are part of the
provisioning fingerprint, so the next `make experiment` sees the change, rebuilds the images
and re-provisions before it runs. `python3 containment/provision_vm.py --check` lists the
changed files.

## Testing

Write the focused test first, watch it fail for the right reason, then implement. Unit tests
use no VM, containers or sockets. The loopback tests use real sockets on 127.0.0.1 only.
[`tests/README.md`](../tests/README.md) maps each area of the protocol to its tests.

| Area | Start from |
| --- | --- |
| Message records, framing, validation | `tests/unit/test_messages.py`, `tests/unit/test_framing.py`, `tests/unit/test_validation.py` |
| Node behaviour and lifecycle | `tests/unit/test_node.py`, `tests/unit/test_lifecycle.py` |
| Background messages | `tests/unit/test_background.py`, `tests/integration/test_background_messages.py` |
| Observer storage | `tests/unit/test_observer_store.py`, `tests/integration/test_observer.py` |
| Real nodes over links | `tests/test_topology_messaging.py`, `tests/integration/test_local_protocol.py` |
| UI labels | `tests/ui/activity_labels.test.cjs` |

```bash
make test                     # unit tests
make test-local               # also the loopback integration tests
node --test tests/ui/*.test.cjs
```

## Checklist

- [ ] The message travels only over existing links and carries no code, files or paths.
- [ ] Malformed input is rejected, and a test proves it.
- [ ] `state_ack` ordering and background messages still behave as before.
- [ ] Replay shows the new activity correctly, if it is recorded.
- [ ] `make test` and `node --test tests/ui/*.test.cjs` pass.
