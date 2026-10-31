# Protocol tests

These tests verify the implemented source-carrying protocol. Unit checks use
in-memory streams and mocked boundaries; opt-in integration checks use loopback
sockets and benign child processes. Missing-module failures are bootstrap
failures, **not behavioral RED evidence**.

## Running the suite

Use Python 3 and pytest, which are included in the project's development
container. No additional test plugins are required. Run commands from the
repository root. The real-process cleanup check targets Fedora/Linux and uses
POSIX `waitpid`.

```bash
python -m pytest --collect-only -q
```

Collection lists the cases without running test bodies or starting their fixtures.
Run the default suite, or just its unit tests:

```bash
python -m pytest -q
python -m pytest tests/unit -q
```

The default suite skips real sockets and subprocesses. Enable them explicitly:

```bash
python -m pytest tests/integration --run-local-integration -q
```

## What each file covers

| File | Behavior | Boundary used |
| --- | --- | --- |
| [unit/test_messages.py](unit/test_messages.py) | Frozen fields on all four message types | Dataclasses |
| [unit/test_framing.py](unit/test_framing.py) | Round trips, adjacent frames, fragmented reads, validation, EOF, size limit | In-memory binary streams |
| [unit/test_executor.py](unit/test_executor.py) | Process launch failures become failure results | Mocked `Popen` |
| [unit/test_lifecycle.py](unit/test_lifecycle.py) | Thread-start failure and close racing with handshake | Mocked boundaries and synchronized threads |
| [unit/test_validation.py](unit/test_validation.py) | Loopback-only addresses and finite positive deadlines | Constructors only |
| [integration/test_resource_lifecycle.py](integration/test_resource_lifecycle.py) | Descendants, launch/shutdown races, concurrency, active shutdown, default timeout, admission deadline | Benign local children and sockets |
| [unit/test_node.py](unit/test_node.py) | Startup order, explicit submission, failed peers, cleanup, CLI defaults and validation | Mocked server/client components |
| [integration/test_local_protocol.py](integration/test_local_protocol.py) | Literal execution, stdout, separate PID, timeout cleanup, handshake and request identity | Real local sockets and child processes |
| [unit/test_observer_store.py](unit/test_observer_store.py) | SQLite persistence, interruption, shutdown distinctions and ordered replay | Temporary database |
| [integration/test_observer.py](integration/test_observer.py) | Infection reports, acknowledged start, preflight, late joins, replay HTTP, idle peer edges | Opt-in loopback sockets |
| [integration/test_connection_lifecycle.py](integration/test_connection_lifecycle.py) | Invalid replies require explicit reconnect; pending handshakes reserve and release capacity | Scripted TCP peer and real server |

[conftest.py](conftest.py) registers `--run-local-integration` and skips marked
tests unless it is present. [../pytest.ini](../pytest.ini) sets the discovery
directory and registers the `local_integration` marker. A marker alone does not
enable execution; the command-line switch is required.

## RED → GREEN → refactor

Implement one increment at a time: messages/framing, execution, server/client,
then node composition. For example, start with one framing test:

```bash
python -m pytest tests/unit/test_framing.py::test_all_message_types_round_trip_in_one_stream -q
```

1. **RED:** Establish importable public interfaces, then run the selected test and
   observe an assertion or behavior failure. A missing module or dependency is a
   setup failure; fix setup before counting the result as behavioral RED.
2. **GREEN:** Add only enough implementation to satisfy that behavior, then run
   the same test again.
3. **Refactor:** Improve structure without changing the public behavior and rerun
   the focused test. Keep these tests during refactoring; no duplicate refactor
   suite is needed.
4. **Verify:** Run `python -m pytest tests/unit -q`. When changing execution or
   transport, also run the explicitly enabled integration group.

For a focused execution check:

```bash
python -m pytest tests/integration/test_local_protocol.py --run-local-integration -k timeout -q
python -m pytest tests/integration/test_connection_lifecycle.py --run-local-integration -q
```

Pytest generates individual cases from `parametrize`, which keeps related examples
together without duplicating test bodies. `F` means a test failed, `E` means setup
or teardown failed, and `s` means a test was skipped. The implementation and its verification record are described in
[the messaging plan](../plan/messaging-implimentation.md#implementation-verification).

## Fixtures and cleanup

- `components` replaces `node.Server` and `node.Client` so unit tests exercise
  orchestration without networking. `monkeypatch` restores replacements afterward.
- `server` starts the real listener on `127.0.0.1` with port `0`, letting the OS
  choose an available test port. Its `finally` block closes the server even when a
  test fails. Production CLI ports remain 1–65535, with a default of 6000.
- `capfd` captures stdout/stderr at the file-descriptor level, including output
  inherited by subprocesses. Execution responses carry status, not printed output.
- `tmp_path` gives the identity-rejection test a temporary marker path. Rejected
  source must never create that marker.
- The timeout test tracks real worker handles and checks that the executor has
  stopped and reaped them. Its fallback cleanup kills and waits for any worker
  left behind by a failing implementation.

## Public contracts pinned by the tests

- `protocol.messages`: frozen dataclasses `Hello(node_id)`, `HelloAck(node_id)`,
  `ExecuteRequest(request_id, node_id, code_block)`, and
  `ExecuteResponse(request_id, node_id, status, error=None)`.
- `protocol.framing`: `write_message(binary_stream, message)` and
  `read_message(binary_stream, max_bytes=...)`. JSON uses a `type` discriminator:
  `hello`, `hello_ack`, `execute_request`, `execute_response`. Each frame ends in
  one newline. Clean EOF returns `None`; malformed, invalid, truncated, or oversized
  frames raise `ProtocolError`. Status values are `success` and `failure`.
- `protocol.executor.execute_code(source, timeout=...)`: returns an object with
  `status` and `error`. Child stdout/stderr inherit the server's descriptors. Launch
  failures and timeouts return failure. The implementation uses `subprocess.Popen`;
  only that process boundary is mocked in unit tests.
- `Server(node_id, host="127.0.0.1", port=6000, allowed_node_ids=...)`:
  `start()` returns when ready, `address` exposes the actual bound host/port (port
  zero is for tests), and `close()` stops workers and connections. The first
  client message must register an allowed ID; requests must match that ID.
- `Client(host, port, node_id, timeout=...)`: `connect()` returns `HelloAck`,
  `send_code(source)` returns a correlated `ExecuteResponse`, and `close()`
  releases the connection. Each request receives a distinct request ID. A response
  timeout, malformed/truncated reply, EOF, or request-ID mismatch closes the
  connection and raises `OSError` (including connection/timeout errors) or
  `ProtocolError`. Submission on an invalid connection raises `ConnectionError`
  until explicit reconnection. Valid execution-failure responses allow reuse.
- The capacity test configures `Server(max_clients=1, handshake_timeout=5, ...)`.
  Pending handshakes count toward capacity, excess sockets close promptly, and
  disconnection releases the slot. Admission retries allow asynchronous cleanup;
  they do not retry code execution. Client invalidation uses events to release a
  late reply only after the timeout, with finite socket and thread deadlines.
- `node.Node(node_id, peers=[(host, port), ...], ...)`: `start()`,
  `send_code(peer_id, source)`, `close()`. It composes module-level `Server` and
  `Client`, starts its server first, sends no work automatically, and closes failed
  connections. Bind failure aborts and cleans up; a failed peer leaves others usable.
- `node.parse_args(argv)` returns argparse-style attributes `node_id`,
  `listen_port`, `peer`, `allow_node_id`, and `demo`. Normal listening ports are
  1–65535. The opt-in demo sends an example source block once per connected peer.

## Coverage limits

The suite covers framing, identity, execution results, timeout delivery, process-group
cleanup, shutdown/launch races, concurrency, bounded admission, configuration and
CLI demo orchestration. It targets Python on Linux/POSIX. It does not prove
containment against deliberately escaping code or verify real experiment isolation.
The integration tests run no VMs, containers, scanning, forwarding, or experiment
topology.


## Observer and replay checks

Run the observer's pure SQLite tests separately from its opt-in socket tests:

```bash
python -m pytest tests/unit/test_observer_store.py -q
python -m pytest tests/integration/test_observer.py --run-local-integration -q
```

Experiment start waits for stable membership and explicit start acknowledgements.
The observer tests shorten the preflight interval to keep tests fast; production
uses five seconds. They do not launch real experiments, VMs, or containers.
