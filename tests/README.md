# Tests

Run every command from the **repository root**. The suite uses pytest (see `pytest.ini`) and,
for the UI, Node's built-in test runner. CI (`.github/workflows/test.yml`) runs both on
Python 3.14.

```bash
make test                       # python3 -m pytest -q: unit tests only
make test-local                 # also the opt-in loopback integration tests
node --test tests/ui/*.test.cjs # UI tests, no extra packages
```

No test starts a VM, a container, scanning, forwarding or an experiment topology. Host
interfaces, libvirt and command runners are mocked, so the suite runs without KVM, libvirt or
root. **A passing suite does not prove isolation.** Mocked checks and loopback TLS are not a
real isolation check; only `containment/verify_isolation.py` on the real host is.

The analysis tests that draw figures are skipped, with the reason shown, when matplotlib is
not installed (`python3 -m pip install --user matplotlib`).

## Layout

| Folder | What is in it |
| --- | --- |
| `tests/*.py` | Host side, topologies, experiment runner, library, analysis, replay |
| `tests/unit/` | Protocol, node, observer, infections, background messages, routes |
| `tests/integration/` | Opt-in: real nodes and an observer on 127.0.0.1 only |
| `tests/ui/` | `observer_ui.html` behaviour on a small DOM stand-in (`mini_dom.cjs`) |
| `tests/fixtures/` | Test-only TLS credentials, libvirt XML, the wizard's expected TOML |

## Selecting tests

```bash
python3 -m pytest --collect-only -q                     # list what would run
python3 -m pytest tests/test_topology_wizard.py -q      # one file
python3 -m pytest tests/unit -q                         # one folder
python3 -m pytest -q -k "router_routes"                 # by name substring
python3 -m pytest tests/integration --run-local-integration -q
```

`tests/conftest.py` registers `--run-local-integration`. Without it, tests marked
`local_integration` are collected but skipped before their fixtures start, so a normal run
opens no listeners and launches no workers. A run that reports zero tests has validated
nothing; check the working directory and the selection.

Run pytest from the repository root, not as `python3 tests/test_x.py`. Running a file directly
puts `tests/` first on the import path, and `containment` and the other top-level packages may
then fail to import (`ModuleNotFoundError`).

## Coverage

| Area | Tests |
| --- | --- |
| Frozen records, v2 negotiation, malformed/source-frame rejection, chunk encoding and framing limits | `unit/test_messages.py`, `unit/test_framing.py`, `unit/test_validation.py`, `unit/test_artifacts.py` |
| Immutable independent policy, certificate identity, run/digest/runtime rejection, Python/ELF format checks | `unit/test_artifacts.py`, `integration/test_artifact_transport.py` |
| Ordered transfer, absolute deadline, single-use staging, expiry, cleanup and verification failure reporting | `unit/test_artifact_server.py`, `integration/test_artifact_transport.py` |
| Missing context, explicit transfer/execute, deferred pings, CLI/demo gating, peer failure and reconnect | `unit/test_node.py`, `unit/test_lifecycle.py`, `integration/test_connection_lifecycle.py` |
| Launch failure, capture-thread setup failure, inherited writers, high descriptors, group cleanup and concurrent/shutdown races | `unit/test_executor.py`, `integration/test_resource_lifecycle.py`, `integration/test_activity_execution.py` |
| Payload/path exclusion from queue, reports, persistence and replay; historical event readability | `unit/test_artifacts.py`, `integration/test_artifact_transport.py`, `integration/test_observer.py` |
| Observer controls, outage/overflow, attribution, saved pagination and lifecycle | `unit/test_observer_store.py`, `unit/test_observer_extended.py`, `integration/test_observer.py` |
| Artifact labels, legacy source labels, status-only completion | `ui/activity_labels.test.cjs` |
| Dashboard rows, open/Back, inline rename, comparison selection across refreshes (shared stand-in `ui/mini_dom.cjs`) | `ui/dashboard.test.cjs` |
| Growth models: recovery of synthetic linear/quadratic/exponential/logistic data, ranking and ties, not-fitted cases (empty, too few points, simultaneous infections, constant counts), strict-JSON metrics | `test_growth.py` |
| Analysis output: figures and tables (incl. `growth_models`), manifest `analysis_version`, regeneration of older output, refusal of another experiment's folder or of an unreadable manifest, growth observations without padding, growth models fitted once per `generate`; the `growth_models` figure's cropped time window, names-only legend, per-model line styles and residual panel | `test_analysis.py` |
| Analysis routes: generate-once manifest, manifest-only file serving, regeneration of older analysis versions, traversal and symlink rejection (`analysis.generate` mocked), an unreadable manifest refused with 503 (real `analysis.generate`) | `unit/test_analysis_routes.py` |
| Analysis panel: spinner, figures, summary and growth model tables as text, PDF/LaTeX downloads, matplotlib error | `ui/analysis_panel.test.cjs` |
| Experiment comparisons: order-independent folder (hashed when long), 2–8 rule, PNG/PDF and manifest, reuse/`force`/version regeneration, refusal of a folder held by other experiments or of `comparisons/` held by an experiment, fits reused; the `growth_comparison` chart's best-fit curves in τ and % of nodes against hand-computed points, colours, line styles, faint points, 100 % line and legend; the reserved `comparisons` name | `test_comparison.py`, `test_experiment_names.py` |
| Comparison route: token required, manifest returned, 400/404/409 mapping, manifest-only serving under `/output/comparisons/` (`analysis.compare` mocked) | `unit/test_comparison_routes.py` |
| Comparison view: "Compare selected" enabled for 2–8, POST with the token, spinner, chart and downloads, names as text, errors, Back with a dropped late answer | `ui/comparison.test.cjs` |

| Topology loading, validation, routability, router routes and every shipped topology | `test_topologies.py` |
| Topology wizard: prompts, presets, routers, cross-network links, router routes, written TOML (`fixtures/wizard_expected.toml`) | `test_topology_wizard.py` |
| Topology picker for `make experiment`: numbered list, invalid topologies skipped, "Create a new topology", no terminal | `test_topology_picker.py` |
| Messaging over topology links | `test_topology_messaging.py`, `integration/test_local_protocol.py` |
| Unattended experiment: topology choice, reset, isolation gate, boot, power-off wait, copy-out, unsynced marker, analysis after sync | `test_run_experiment.py`, `test_run_experiment_analysis.py` |
| Host setup (Fedora, Ubuntu and CachyOS/Arch package managers, provisioning network, kernel readability incl. the `/usr/lib/modules` fallback), preflight, teardown (incl. network autostart revert), group activation, VM lifecycle, provisioning fingerprint | `test_setup_host.py`, `test_preflight.py`, `test_teardown_host.py`, `test_with_host_groups.py`, `test_vm.py`, `test_provision_vm.py` |
| Isolation audit and verification; VM reset, start, stop and power-off wait | `test_isolation.py`, `test_isolation_verification.py`, `test_orchestrator.py` |
| Guest control: isolation gate, image load, run and power-off | `test_guest_control.py` |
| Results copy-out and library merge, experiment names, clearing the library | `test_results.py`, `test_experiment_library.py`, `test_experiment_names.py`, `test_clear_experiments.py` |
| Replay server | `test_replay.py` |
| Node image (Containerfile) | `test_containerfile.py` |
| Infections and background messages | `unit/test_infection.py`, `unit/test_infections.py`, `unit/test_background.py`, `integration/test_infection_handshake.py`, `integration/test_background_messages.py` |
| Unattended observer run on loopback | `integration/test_auto_experiment.py` |
| Replay-only UI, play/pause, delete, snapshot export | `ui/replay_only.test.cjs`, `ui/play_pause.test.cjs`, `ui/delete_experiment.test.cjs`, `ui/export_snapshot.test.cjs` |

### Host-side tests in more detail

The preflight tests cover configuration parsing, KVM/libvirt error handling,
available RAM and storage checks, existing-domain lookup, early failure,
resource cleanup, and CLI behavior. Temporary directories exercise filesystem
handling, and strict libvirt doubles reject unexpected VM lifecycle calls.

VM manager tests exercise preflight gating, existing-domain XML policy,
lookup error classification, offline QCOW2 validation, checksum receipts,
publication races, lifecycle dispatch, and cleanup. Setup-script tests verify
download integrity, private password-file handling, atomic publication, and
refusal to trust legacy images. Their fake VM operations only record calls.

The tests do not create or start VMs. Passing them does not prove that a real
host supports KVM or that an experiment is network-isolated. See the
[containment documentation](../containment/README.md) for host setup, preflight
validation and the distinction from isolation verification.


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


### Protocol artifact tests

Unit tests use synthetic bytes and mocked boundaries. Integration tests use real loopback
sockets and TLS, synthetic non-executable transfer data, and mocked artifact launches. Received
artifact bytes are never executed. Real `.pyc` and ELF end-to-end execution is outside this
suite. It remains blocked on a separate trusted controller and a verified isolated runtime.

The process-group cleanup tests target Fedora/Linux/POSIX. They use signals and `waitpid`. The
inherited-pipe and high-descriptor regressions use local OS pipes. The latter needs a
descriptor limit above 1024 and skips only where such a descriptor cannot be allocated.

## Test-first workflow

For each behaviour change:

1. Write the focused test.
2. Watch it fail for a reason related to the behaviour. A missing import or dependency is a
   setup failure, not a real failing test.
3. Implement the minimum to make it pass.
4. Refactor while it keeps passing.
5. Run the relevant regression checks.

Documentation-only changes need no failing-test step.

## Coverage measurement

Python's standard-library tracer works without extra packages:

```bash
python3 -m trace --count --summary --missing \
  --coverdir /tmp/networking-worm-coverage --ignore-dir /usr \
  --module pytest -q
```

This measures executable lines, not branches. With the `coverage` package installed:

```bash
python3 -m coverage run --branch -m pytest -q
python3 -m coverage report -m
```
