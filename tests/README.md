# Protocol tests

Tests cover peer protocol v2, controller-gated artifact operations, observer
metadata exclusion, replay, and resource lifecycle. Unit tests use synthetic bytes
and mocked boundaries. Opt-in integration tests use real loopback sockets and TLS,
synthetic non-executable transfer data, and mocked artifact launches. Some exercise
the internal launch machinery using benign test-owned Python commands; received
artifact bytes are never executed.

## Commands

Run from the repository root using Python 3 and pytest from the development image:

```bash
python -m pytest --collect-only -q
python -m pytest tests/unit -q
python -m pytest tests/integration --run-local-integration -q
node --test tests/ui/activity_labels.test.cjs
```

`python -m pytest -q` runs the unit suite and skips opt-in integration bodies before
fixtures start. `tests/conftest.py` registers `--run-local-integration`; the
`local_integration` marker alone does not enable sockets or subprocesses. The UI
formatter checks use Node's built-in test runner without additional packages.

Focused regression commands:

```bash
python -m pytest tests/unit/test_artifacts.py tests/unit/test_artifact_server.py tests/unit/test_executor.py -q
python -m pytest tests/integration/test_artifact_transport.py --run-local-integration -q
```

The target is Fedora/Linux/POSIX. Process-group cleanup uses signals and `waitpid`;
the inherited-pipe and high-descriptor regressions use local OS pipes. The latter
requires a descriptor limit above 1024 and skips only where such a descriptor
cannot be allocated. No tests start VMs, containers, scanning, forwarding, or an
experiment topology. Mocked checks and loopback TLS do not prove isolation.

## Coverage

| Area | Tests |
| --- | --- |
| Frozen records, v2 negotiation, malformed/source-frame rejection, chunk encoding and framing limits | `unit/test_messages.py`, `unit/test_framing.py`, `unit/test_artifacts.py` |
| Immutable independent policy, certificate identity, run/digest/runtime rejection, Python/ELF format checks | `unit/test_artifacts.py`, `integration/test_artifact_transport.py` |
| Ordered transfer, absolute deadline, single-use staging, expiry, cleanup and verification failure reporting | `unit/test_artifact_server.py`, `integration/test_artifact_transport.py` |
| Missing context, explicit transfer/execute, deferred pings, CLI/demo gating, peer failure and reconnect | `unit/test_node.py`, `unit/test_lifecycle.py`, `integration/test_connection_lifecycle.py` |
| Launch failure, capture-thread setup failure, inherited writers, high descriptors, group cleanup and concurrent/shutdown races | `unit/test_executor.py`, `integration/test_resource_lifecycle.py`, `integration/test_activity_execution.py` |
| Payload/path exclusion from queue, reports, persistence and replay; historical event readability | `unit/test_artifacts.py`, `integration/test_artifact_transport.py`, `integration/test_observer.py` |
| Observer controls, outage/overflow, attribution, saved pagination and lifecycle | `unit/test_observer_store.py`, `unit/test_observer_extended.py`, `integration/test_observer.py` |
| Artifact labels, legacy source labels, status-only completion | `ui/activity_labels.test.cjs` |

## Fixtures and safety boundary

`tls_policy` builds test-only controller doubles. `artifact_pair` uses the public
test credentials in `fixtures/tls`, real loopback mutual TLS, synthetic files with
CPython headers and deliberately non-code bodies, and mocked artifact launches.
These fixtures never establish production authorization or isolation. See
[the fixture note](fixtures/tls/README.md).

`run_local_worker` exercises internal process launch/cleanup with commands owned
by the test. It does not decode or execute incoming artifact data. Network
execution tests can replace the artifact launch boundary with that helper to
check timeout, output, and shutdown behavior while keeping transfer data inert.

`components` replaces node server/client components for orchestration tests.
`tmp_path` provides disposable files/databases. Socket fixtures use OS-assigned
ports and finally blocks to release connections and servers. Worker tests retain
fallback termination/reaping logic if an assertion fails.

## Public contract and test-first workflow

The [artifact API and build/approval workflow](../docs/artifact-messaging.md)
describe the implemented interfaces. `send_artifact` returns verified receipt;
`execute_artifact` explicitly consumes the staged digest and returns status. The
old source submission and source executor APIs are removed. Observer output is
activity data, never part of a peer execution response.

For each behavior change, write the focused test, observe a behavior-related RED,
implement minimum GREEN, refactor while passing, then run relevant regression
checks. Missing imports or dependencies are setup failures, not RED evidence.
The cleanup regressions reproduce filesystem-close failure and a retained pipe
writer without executing any artifact. Documentation-only changes do not require
a behavioral RED/GREEN cycle.

Real `.pyc` and ELF end-to-end execution is outside this suite and remains blocked
on the separate trusted controller and verified isolated runtime. Record those
results separately when that environment exists.
