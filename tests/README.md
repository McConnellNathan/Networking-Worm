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
node --test tests/ui/*.test.cjs
```

`python -m pytest -q` runs the unit suite and skips opt-in integration bodies before
fixtures start. `tests/conftest.py` registers `--run-local-integration`; the
`local_integration` marker alone does not enable sockets or subprocesses. The UI
checks (labels, dashboard, replay controls, snapshot export) use Node's built-in test runner without additional packages.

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
| Dashboard rows, open/Back, inline rename, comparison selection across refreshes (shared stand-in `ui/mini_dom.cjs`) | `ui/dashboard.test.cjs` |
| Growth models: recovery of synthetic linear/quadratic/exponential/logistic data, ranking and ties, not-fitted cases (empty, too few points, simultaneous infections, constant counts), strict-JSON metrics | `test_growth.py` |
| Analysis output: figures and tables (incl. `growth_models`), manifest `analysis_version`, regeneration of older output, refusal of another experiment's folder or of an unreadable manifest, growth observations without padding, growth models fitted once per `generate`; the `growth_models` figure's cropped time window, names-only legend, per-model line styles and residual panel | `test_analysis.py` |
| Analysis routes: generate-once manifest, manifest-only file serving, regeneration of older analysis versions, traversal and symlink rejection (`analysis.generate` mocked), an unreadable manifest refused with 503 (real `analysis.generate`) | `unit/test_analysis_routes.py` |
| Analysis panel: spinner, figures, summary and growth model tables as text, PDF/LaTeX downloads, matplotlib error | `ui/analysis_panel.test.cjs` |
| Experiment comparisons: order-independent folder (hashed when long), 2–8 rule, PNG/PDF and manifest, reuse/`force`/version regeneration, refusal of a folder held by other experiments or of `comparisons/` held by an experiment, fits reused; the `growth_comparison` chart's best-fit curves in τ and % of nodes against hand-computed points, colours, line styles, faint points, 100 % line and legend; the reserved `comparisons` name | `test_comparison.py`, `test_experiment_names.py` |
| Comparison route: token required, manifest returned, 400/404/409 mapping, manifest-only serving under `/output/comparisons/` (`analysis.compare` mocked) | `unit/test_comparison_routes.py` |
| Comparison view: "Compare selected" enabled for 2–8, POST with the token, spinner, chart and downloads, names as text, errors, Back with a dropped late answer | `ui/comparison.test.cjs` |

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
# Running the tests

Run commands from the **repository root**, the directory containing both
`containment/` and `tests/`:

```bash
python3 -m unittest discover -s tests -v
```

The tests require Linux and Python 3.11 or newer. They use the standard-library
`unittest` framework, so no additional test dependencies are needed. QEMU,
KVM hardware, libvirt, psutil, and a local `vm.toml` are not required: host
interfaces are mocked and configuration fixtures are supplied by the tests.
Setup-script tests also require Bash. They run a copied script with inert
privileged/network command doubles and refuse writes outside a temporary
directory. They never execute real `sudo`, download an image, or customize a VM.
The optional root `environment.yml` is not required to run this suite.

## Run a smaller selection

Run only the preflight test file:

```bash
python3 -m unittest discover -s tests -p 'test_preflight.py' -v
```

Select the VM manager or provisioning script in the same way:

```bash
python3 -m unittest discover -s tests -p 'test_vm.py' -v
python3 -m unittest discover -s tests -p 'test_setup_host.py' -v
```

Run one test by matching its name with `-k`:

```bash
python3 -m unittest discover -s tests -v -k test_missing_qemu
```

The `-k` option also accepts a class-name substring, such as `ResourceTests`.
Check the reported test count to confirm your selection found tests.

## Read the results

With `-v`, each test reports its name and result. A successful run ends with
`OK` and exits with status 0. A failure ends with `FAILED`, includes a traceback,
and exits with a nonzero status. A run reporting zero tests has not validated
the implementation; check your working directory and selection arguments.

## Fix `ModuleNotFoundError: No module named 'containment'`

Running `python3 tests/test_preflight.py` directly puts `tests/` on Python's
module search path. The sibling `containment/` package may then be unavailable.

Change to the repository root and use the `python3 -m unittest discover`
command above. This makes the repository root available for imports without
editing `sys.path` or setting `PYTHONPATH`. If your editor's run button executes
the file directly, use its terminal and the documented command instead.

## What these tests verify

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

## Coverage without additional packages

Use Python's standard-library tracer from the repository root:

```bash
python3 -m trace --count --summary --missing \
  --coverdir /tmp/networking-worm-coverage --ignore-dir /usr \
  --module unittest discover -s tests -q
```

This measures Python executable-line coverage, not branch coverage. Subprocess
doubles are checked by `test_setup_host.py`. Reports are written under
the supplied temporary directory. If using the optional environment's
`coverage` package, an alternative with branch measurement is:

```bash
python3 -m coverage run --branch --source=containment.host -m unittest discover -s tests
python3 -m coverage report -m
```
