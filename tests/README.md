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

## Run a smaller selection

Run only the preflight test file:

```bash
python3 -m unittest discover -s tests -p 'test_preflight.py' -v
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

The tests do not create or start VMs. Passing them does not prove that a real
host supports KVM or that an experiment is network-isolated. See the
[host preflight documentation](../containment/host/README.md) for manual host
validation and the distinction from isolation verification.
