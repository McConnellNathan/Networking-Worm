# PR #19 local validation record

## Starting point

- Branch: `feature/8-create-fedora-server-vm`; clean working tree at inspection.
- Starting commit: `fff19f2` (`Linted file/merged with other Pr`).
- The branch already contained merge `1b9b384` and preflight commit `f826572`.
- `git diff containment -- containment/host/preflight.py` was empty. The shared
  preflight module remains unchanged by this refactor.
- Baseline: **59 preflight tests passed** with standard-library unittest.

## Red: tests before production changes

`tests/test_vm.py` was written and executed against the original `vm.py` before
any production edit. Hypervisor calls and qemu-img were mocked; filesystem
writes were restricted to temporary fixtures. Command:

```bash
python3 -m unittest discover -s tests -p 'test_vm.py' -v
```

Result: **33 run, 5 passed, 27 failures, 1 error**. The error was an XML parse
failure caused by an apostrophe/ampersand in a disk path. The failing cases were:

- `ERROR: test_xml_escapes_storage_path`
- `FAIL: test_close_is_idempotent`
- `FAIL: test_creation_reuses_shared_preflight_and_config`
- `FAIL: test_existing_corrupt_image_is_rejected`
- `FAIL: test_existing_domain_is_validated_without_redefinition`
- `FAIL: test_existing_domain_other_disk_is_rejected`
- `FAIL: test_existing_external_data_file_is_rejected`
- `FAIL: test_existing_qemu_commandline_is_rejected`
- `FAIL: test_existing_wrong_backing_is_rejected_without_overwrite`
- `FAIL: test_existing_wrong_capacity_is_rejected`
- `FAIL: test_existing_wrong_format_is_rejected`
- `FAIL: test_failed_preflight_blocks_creation`
- `FAIL: test_failed_preflight_blocks_direct_disk_creation`
- `FAIL: test_failed_preflight_blocks_start`
- `FAIL: test_force_stop_cli_never_creates_a_missing_domain_or_disk`
- `FAIL: test_lookup_other_failure_is_not_missing`
- `FAIL: test_malformed_existing_xml_is_rejected`
- `FAIL: test_matching_name_with_network_is_rejected_for_creation`
- `FAIL: test_matching_name_with_network_is_rejected_for_start`
- `FAIL: test_missing_base_is_rejected_before_disk_creation`
- `FAIL: test_modified_base_is_rejected`
- `FAIL: test_name_cannot_escape_storage_directory`
- `FAIL: test_overlay_symlink_is_rejected`
- `FAIL: test_relative_base_path_is_rejected`
- `FAIL: test_start_checks_inactive_definition_even_when_live_xml_looks_safe`
- `FAIL: test_start_valid_domain`
- `FAIL: test_stop_cli_never_creates_a_missing_domain_or_disk`
- `FAIL: test_unverified_base_is_rejected`

The setup tests were likewise run before changing `setup_host.sh`:

```bash
python3 -m unittest discover -s tests -p 'test_setup_host.py' -v
```

Result: **7 run, 1 passed, 5 failures, 1 error**. The error was a missing
post-customization checksum receipt. Password tests used a synthetic fixture
password only. All privileged/network commands were inert doubles.

- `ERROR: test_success_records_customized_digest`
- `FAIL: test_checksum_mismatch_prevents_customization_and_publication`
- `FAIL: test_customization_failure_leaves_no_public_image`
- `FAIL: test_download_failure_leaves_no_public_image`
- `FAIL: test_legacy_image_without_receipt_is_rejected`
- `FAIL: test_password_never_appears_in_arguments_or_trace`

## Green and refactor

The first implementation passed the original **33/33 VM** and **7/7 setup**
tests. Follow-up review added failing regressions for an unclassified libvirt
state-query failure and an XML backingStore element that could disable the
verified chain. Both were reproduced and fixed before further cleanup.

The manager retains its public lifecycle methods and uses shared configuration
loading, connection handling, and preflight. It opens connections lazily,
keeps stop dispatch separate from creation, and uses typed errors and a context
manager for cleanup. Additional tests exercise real temporary TOML files,
strict XML policy, command failures, atomic disk publication, import without
libvirt, and cleanup error chaining. No test requires an installed hypervisor.
The single root `environment.yml` is a separate optional environment change.

## Final verification

```bash
python3 -m unittest discover -s tests -v
python3 -m trace --count --summary --missing \
  --coverdir /tmp/pr19-coverage --ignore-dir /usr \
  --module unittest discover -s tests -q
bash -n containment/host/setup_host.sh
```

- **127/127 tests passed**: 59 preflight, 61 VM manager, 7 provisioning.
- Python executable-line coverage with the standard-library tracer:
  - `containment.host.vm`: **99.4%** (306 of 308 executable lines).
  - `containment.host.preflight`: **99.0%** (295 of 298 executable lines).
- These are line percentages, not branch coverage. Bash/subprocess execution
  is excluded; seven behavioral tests cover provisioning. Remaining unexecuted
  VM lines are the missing-emulator error and an additional unexpected-device
  structural error path. Equivalent dependency/device rejection paths are
  exercised elsewhere, but these particular lines remain untested.
- Shell syntax validation passed. No Conda environment was created or solved,
  and no dependencies were installed. Tests ran on the available Python 3.14
  interpreter, not every supported Python version.

## Requirements and integration boundaries

| Requirement | Implementation/evidence |
| --- | --- |
| Failed preflight blocks creation/start | Shared preflight runs before mutation, including direct disk creation |
| Existing domains require inspection | Live/persistent XML, configured resources/disk/emulator, restricted devices |
| Missing domain versus libvirt errors | Only VIR_ERR_NO_DOMAIN returns None; other failures retain their cause |
| Stop commands never create resources | CLI dispatch tests and direct-method tests; no resource preflight on stop |
| Existing QCOW2 validation | Base receipt, format/capacity/backing/data-file checks, nonrepairing qemu-img check |
| XML validity and no external interfaces | ElementTree serialization and restrictive existing-domain policy |
| Secure provisioning | Verified download digest, private password file, tracing disabled, no-clobber publication |
| Hardware-independent tests | Fake libvirt/qemu and guarded setup command doubles; temporary paths only |

Before real deployment, an operator must authenticate the exact Fedora image's
checksum against Fedora's signing keys, then explicitly run provisioning on an
authorized host. Legacy images without a trusted receipt are rejected. The
local receipt assumes administrator-controlled image/receipt storage and does
not replace the signed upstream checksum.

Real KVM/libvirt XML normalization, QEMU image locking, Fedora customization,
SELinux/AppArmor policy, and storage traversal by the QEMU service user remain
unverified. The strict XML policy may require a reviewed adjustment for the
actual host's normalized XML. Conda creation requires system libvirt headers
and build tools for its pip-installed bindings. No experiment was run, no host
networking was modified, and no real VM or privileged setup command was used.
Full guest/container isolation verification remains issues #10 and #14.

Checks assume trusted host administrators and no concurrent out-of-band domain
or image changes; they are not atomic with unrelated libvirt clients. Existing
active domains receive XML checks only and are not restarted or subjected to
offline disk inspection. A failed definition retains its validated overlay for
explicit inspection/retry. Image/receipt publication is fail-closed but not a
two-file transaction; an interrupted install can require operator recovery.

All changes remain local; no commits, pushes, merges, branch changes, or pull
request mutations were performed.
