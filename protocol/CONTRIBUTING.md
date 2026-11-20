# Contributing to the messaging protocol

`protocol/` holds the messaging between **nodes** and between nodes and the **observer**. This
guide covers the rules every message must follow, the message kinds that exist today, and how
to add a new message or special handling on a node. Terms are defined in
[GLOSSARY.md](../GLOSSARY.md).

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

Peer connections also use `hello` / `hello_ack` for registration and `ping_request` /
`ping_ack` for liveness checks. Pings do not generate activity. Artifact and execution records
exist in the codec, but require a separately injected trusted controller context; registering
a wire type does not authorize transfer or execution.

Two behaviours a new message must not break:

- **`state_ack` ordering.** An infected node spreads only after the observer has acknowledged
  saving its infected state. So a replay never shows a node infected by one still recorded as
  healthy.
- **Background messages** use the same peer connections as infections. They start as soon as
  the experiment starts, then repeat every 0.5–2 seconds (configurable per topology under
  `[topology.background_messages]`). They exist so that infection traffic is not the only
  traffic on the wire.

## Module map

| Module | Responsibility |
| --- | --- |
| [`messages.py`](messages.py) | Frozen dataclass records for peer messages |
| [`framing.py`](framing.py) | Wire type registry, field validation and bounded newline-delimited JSON encoding/decoding |
| [`validation.py`](validation.py) | Endpoint and identity validation; process-local topology address allowlist |
| [`transport.py`](transport.py) | Socket stream wrapper with absolute frame deadlines |
| [`server.py`](server.py), [`client.py`](client.py) | The listening and dialling sides of a node |
| [`activity.py`](activity.py) | Activity records reported to the observer |
| [`observer_client.py`](observer_client.py) | A node's connection to the observer |
| [`background.py`](background.py) | Background message text and timing |
| [`artifacts.py`](artifacts.py), [`executor.py`](executor.py) | Controller-gated artifact machinery. Disabled for real transfer; tests only |
| [`examples.py`](examples.py) | Controller-gated artifact demonstration; standalone use fails closed |

## Adding background messages vs other messages

Choose by what the receiver should do, not by how often the sender runs. A periodic message
is not automatically background traffic. There is no generic `background = true/false`
flag: the peer record class selects the handler, while activity's `kind` selects its replay
label and traffic category.

| You want to add… | Use this path |
| --- | --- |
| Another harmless chat phrase | Add a string to `background.TEXTS` |
| A different chat rate | Configure `[topology.background_messages]` |
| One explicit harmless chat message | Call `Node.send_background(peer_id, text)` |
| A different infection spreading strategy | Reuse `Node.send_infection(peer_id)`; follow the [infection guide](../infections/CONTRIBUTING.md) |
| A new structured request or receiver action | Add a separate request/ack pair using the steps below |

### Adding background chat

Background messages are text that the receiver records and acknowledges, without changing
health or interpreting the text as instructions.

1. **Add wording in [`background.py`](background.py).** Append a unique string to `TEXTS`,
   such as `"Team meeting starts in ten minutes."`. Keep it printable and 1–256 characters;
   tabs and newlines are invalid. `BackgroundSender.send_one()` already chooses a random
   phrase and a random currently connected linked peer. No new dataclass, wire type,
   handler, observer field or UI label is needed for another phrase.
2. **Set timing in the topology if needed.** The optional table below controls the existing
   sender for all nodes in that topology. Only these three settings are supported; there
   is no per-topology phrase list. Intervals must be finite positive numbers with
   `min_interval <= max_interval`.

   ```toml
   [topology.background_messages]
   enabled = true
   min_interval = 2
   max_interval = 8
   ```

3. **Use the existing node API for explicit text.** Within code that already owns a started
   node in an authorized experiment, choose a peer from `node.connected_peer_ids()` and
   call `node.send_background(peer_id, "Team meeting starts in ten minutes.")`. The call
   waits for `BackgroundAck`; the client creates and checks the `message_id`. An absent or
   failed connection raises an error; the method does not open a connection to a new
   destination. `enabled = false` disables the automatic sender, not explicit API calls.
4. **Preserve lifecycle and reporting.** The automatic sender starts on `run_active` via
   `Node.on_run_started()`, sends immediately, then waits a random interval between sends.
   It runs on healthy and infected nodes and stops with the node. Sending and reception
   report `kind = 'background'`, including the text; the observer saves activity only for
   the active or ending experiment. `traffic.pdf` counts the sender's `sent` report once.
   Neither node writes the chat text to disk.
5. **Check the relevant tests.** `tests/unit/test_background.py` checks all phrases for
   uniqueness and valid text, plus sending and timing with fake nodes and injected
   randomness. Add cases there for any sender behavior change. Changes to topology
   settings also need `tests/test_topologies.py`; changes to labels need
   `tests/ui/activity_labels.test.cjs`. Loopback delivery and unchanged health are covered
   by `tests/integration/test_background_messages.py` when explicitly enabled.

Do not put commands or encoded payloads in background text and add a receiver that acts
on them. That changes the protocol's semantics and needs a distinct message type.

### Adding a non-background message

For a new infection strategy, keep the existing `InfectionRequest` / `InfectionAck` pair
and add the behavior under `infections/`. The node already handles health transitions,
attribution and waiting for `state_ack`; the [infection guide](../infections/CONTRIBUTING.md)
explains registration and topology selection.

For a new request with different semantics, first specify its fields, receiver action,
reply and failure behavior. For example, a hypothetical experiment notice could use these
records (these classes are illustrative and are not implemented):

```python
@dataclass(frozen=True)
class NoticeRequest:
    """Record an experiment notice without changing node health."""

    request_id: str
    node_id: str
    text: str


@dataclass(frozen=True)
class NoticeAck:
    """Acknowledge the notice identified by request_id."""

    request_id: str
    node_id: str
```

Follow **Defining a new message type** and **Handling a message on a node** below to import
`dataclass`, register and validate both records, implement the server branch and client
method, and expose `Node.send_notice()` through `_send_to_peer()`. Those changes are all
needed before the example can be sent. Adding the classes alone is insufficient.

If the notice should appear in replay, add `notice` to the activity kind allowlist and
report `sent` / `received` metadata with `kind = 'notice'`. This is separate from the wire
names `notice_request` / `notice_ack`. Test its validation, correlation, admitted-peer
checks, unchanged health and replay label. Follow **Recording and replaying a new message**
below if it also needs a new traffic series: existing analysis will ignore `notice`.

A new type does not automatically get a scheduler or topology option. Decide explicitly
which existing experiment component calls it and when; any new configuration must be
validated and passed through to the node. Keep harmless notices independent of infection
callbacks. If the intended operation is infection, use the existing infection API instead.

## Defining a new message type

Use `BackgroundMessage` / `BackgroundAck` and `Client.send_background()` as the example for
a benign data message. If you only want another office-chat phrase, add it to `TEXTS` in
[`background.py`](background.py); that needs no new wire type.

1. **Declare the records in [`messages.py`](messages.py).** Define a request and, when a reply
   is needed, its acknowledgement with `@dataclass(frozen=True)`. Frozen dataclasses reject
   field reassignment; use immutable field values too. Include `node_id` and a correlation
   ID. The general decoder expects `request_id` on all non-handshake records except the
   background pair, which uses `message_id`. Prefer `request_id` for a new pair. Document
   what the message does and whether it has side effects.
2. **Register both wire names in `framing.TYPES`.** For example, a hypothetical
   `NoticeRequest` / `NoticeAck` pair would use `notice_request` / `notice_ack`. These names
   become the JSON `type` field. `write_message()` finds records by their exact class;
   `read_message()` uses the same registry to reconstruct them. No package export list in
   `protocol/__init__.py` needs updating.
3. **Validate every new field in `framing._decode()`.** Dataclass annotations do not enforce
   runtime types. The constructor rejects unknown fields and missing required fields, but
   fields with defaults may be omitted. Existing ID validation requires nonblank strings
   of at most 128 characters. Add explicit type, range, length and allowed-value checks for
   the new payload. Use `type(value) is int` when booleans must not count as integers.
   Background text, for example, must be printable and 1–256 characters. Raise
   `ProtocolError` for invalid input. Both reading and writing run these checks.
4. **Keep the existing framing and handshake.** Each peer frame is one UTF-8 JSON object
   followed by a newline, bounded to 64 KiB including that newline. Partial EOF, invalid
   JSON/UTF-8, oversized frames and unknown wire types are rejected. `Hello` and `HelloAck`
   must explicitly carry integer `version = 2` on the wire. There is no capability
   negotiation or fallback: adding a type does not make an older peer understand it. An
   additive type normally needs no framing change or per-message version field, but both
   endpoints must support it. A deliberate incompatible protocol revision requires
   coordinated handshake, decoder and test changes.
5. **Add the send and receive paths below.** Registering a record only makes it decodable;
   it does not admit it as a server request. Handle benign data separately from
   `ArtifactOffer`, staging and `ExecuteRequest`. Do not call artifact or execution APIs
   from the new handler. Peer records are never automatically forwarded to the observer;
   report only deliberately selected activity metadata as described below.

Cover record immutability, round trips, missing/extra fields, wrong types and payload/frame
limits in the focused unit tests. Also test rejection at the handler boundary: a valid
record can still be invalid for this connection or request sequence.

## Handling a message on a node

[`Server._handle()`](server.py) owns incoming peer dispatch. It reads `Hello`, admits only
configured node IDs, optionally authenticates through the trusted TLS context, and writes
`HelloAck`. It then reads requests sequentially on that connection. Dispatch is an
`isinstance` chain, not a handler registration table.

To add a handler:

1. Import the request and reply classes in `server.py`. Extend the allowed request tuple
   in `_handle()` (currently `ArtifactOffer`, `BackgroundMessage`, `ExecuteRequest`,
   `InfectionRequest`, `PingRequest`). Keep the check that each request's `node_id` matches
   the admitted `Hello.node_id`, and keep the rule that a staged artifact must be executed
   next.
2. Add an `isinstance(request, YourRequest)` branch before the execution path at the end
   of the loop. Perform only the intended bounded operation. Reset the stream deadline as
   the existing handlers do, then use `write_message(stream, YourAck(...))` with the same
   correlation ID and the server's own `node_id`. End the branch with `continue` so it
   cannot fall through into execution.
3. Reject invalid semantics with `ProtocolError`. `_handle()` catches it as a `ValueError`
   and closes/cleans up the connection; there is no generic error-reply message. An unknown
   wire type fails in `read_message()` before dispatch. A known type that is not an allowed
   request (including an unsolicited acknowledgement) also closes the connection.
4. Add a method to [`Client`](client.py), following `send_background()` or `send_infection()`.
   Hold `_lock` for the whole request/reply exchange, call `_check_staged()`, require an
   established connection, create a correlation ID and reset the deadline. Validate the
   reply class, correlation ID and peer identity. `_correlate()` supports `request_id`
   pairs; the background pair checks `message_id` explicitly. On `OSError` or
   `ProtocolError`, close the client and re-raise. Do not silently retry requests with
   side effects.
5. Expose a method on [`Node`](../node.py) through `_send_to_peer(peer_id, method, *args)`.
   It selects an existing connected peer and drops failed clients. Any periodic sender
   must use configured peers and respect node start/stop, as `BackgroundSender` does.

For activity, client `_activity()` and server `_activity()` pass bounded metadata to their
`on_activity` callback. Background reception uses `_background_activity()` to map its
`message_id` into activity's `request_id`. `Node` wires both sides to
`ObserverReporter.activity()` when a reporter is configured. Activity callbacks are best
effort: their failures do not fail the peer request, so test metadata validation directly
as well as checking replay output.

Benign data handlers must leave health unchanged. Infection requests alone call the node's
`on_infection` callback (`Node._infect()`), which records `infected_by`, changes health once,
notifies the reporter and starts the infection worker. `InfectionAck` acknowledges the peer
request; it is **not** `state_ack`. Before running the infection's `on_infected()` method,
`Node._run_infection()` waits for `ObserverReporter.wait_infection_recorded()` when reporting
is enabled. The observer sends `state_ack` only after saving the state snapshot; it refers
to that snapshot's `seq`, not a peer request ID. Keep this wait in the worker, so replying
to the incoming peer request does not wait on the observer. Background traffic does not
wait for an infection acknowledgement or change the infection state.

## Recording and replaying a new message

The observer channel is separate from peer framing. [`ObserverReporter`](observer_client.py)
sends newline-delimited JSON dictionaries for `register`, `state`, `heartbeat` and
`activity`, and handles run controls and `state_ack`. These are not records in
`framing.TYPES`. A new peer type normally needs an activity report, not a new observer
command or report type.

1. **Allowlist the activity metadata.** In [`activity.py`](activity.py),
   `observer_metadata()` rejects unknown keys and invalid values rather than stripping
   them. `_CHOICES['kind']` currently allows `artifact`, `infection` and `background`;
   extend it for a distinct new activity kind. Reuse `event = 'sent'` / `'received'` where
   appropriate. A new event name needs an addition to `_CHOICES['event']`; a new field
   needs its own bounded scalar validation. Include `request_id` and `peer_id` to correlate
   the two ends. Never serialize a whole peer record, artifact contents, chunks or local
   paths into activity. Test both accepted metadata and forbidden payloads.
2. **Queue and store the report.** `ObserverReporter.activity()` validates before queueing
   and adds `instance_id` and `run_id` to the envelope. The queue holds at most 1,000 events;
   overflow is counted in `lost` activity, and reporting is not a reliable delivery log.
   [`Observer._add_activity()`](../observer.py) validates again and records only participants
   of the active or ending run. SQLite stores the event with outer `kind = 'activity'`,
   the reporting `node_id`, a timestamp and JSON `data` containing the metadata. The inner
   `data.kind` identifies your message family. The
   [library merge](../containment/host/results.py) copies `events.data` unchanged, so adding
   a metadata kind or field does not require a database column or per-kind merge code.
3. **Check the replay label.** [`eventLabel()` in observer_ui.html](../observer_ui.html)
   already prints `data.event`, `data.kind`, `peer_id`, `text`, status and correlation IDs.
   A new kind using those fields needs a regression case in
   [`activity_labels.test.cjs`](../tests/ui/activity_labels.test.cjs), but no formatter
   branch. If the label needs a new field, extend `eventLabel()` and its tests. Keep
   `showEvents()` rendering labels through `textContent`, so message text stays text.
   Activity alone does not update graph health; `applyEvent()` uses state/online/join and
   offline events for that. Preserve labels for older saved experiments.
4. **Decide how analysis should count it.** [`analysis.series.traffic()`](../analysis/series.py)
   currently counts only `sent` activity whose inner kind is `background` or `infection`.
   A send counts once, even though reception is recorded too; acknowledgements and other
   kinds are excluded. A new kind will appear in replay but not automatically in
   `traffic.pdf`. To plot it, update the series return values and their consumers in
   [`analysis/figures.py`](../analysis/figures.py), including the legend and analysis tests.
   When changing generated output, update `ANALYSIS_VERSION` in
   [`analysis/output.py`](../analysis/output.py) so saved output is regenerated.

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
