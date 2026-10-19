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
[host preflight documentation](../containment/host/README.md) for manual host
validation and the distinction from isolation verification.

## Coverage without additional packages

Use Python's standard-library tracer from the repository root:

```bash
python3 -m trace --count --summary --missing \
  --coverdir /tmp/networking-worm-coverage --ignore-dir /usr \
  --module unittest discover -s tests -q
```

This measures Python executable-line coverage, not branch coverage. The Bash
script and its subprocess doubles are not included in the Python percentage;
their behavior is checked by `test_setup_host.py`. Reports are written under
the supplied temporary directory. If using the optional environment's
`coverage` package, an alternative with branch measurement is:

```bash
python3 -m coverage run --branch --source=containment.host -m unittest discover -s tests
python3 -m coverage report -m
```

See [PR #19 validation record](PR19-validation.md) for the original failing test
results, final coverage, and outstanding real-host integration requirements.
