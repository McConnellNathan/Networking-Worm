# Issue #9 Validation

## Overview

Implements Fedora Server guest provisioning and strict separation between **Provisioning Mode** and **Experiment Mode** ([Issue #9](https://github.com/McConnellNathan/Networking-Worm/issues/9)).

## Automated Test Suite

Run from the repository root:

```bash
python3 -m unittest discover -s tests -v
bash -n containment/host/setup_host.sh
bash -n containment/guest/provision.sh
```

The test suite contains **168 test methods** (all passing):

- 59 host preflight tests (`tests/test_preflight.py`);
- 74 VM manager tests (`tests/test_vm.py`);
- 20 host setup tests (`tests/test_setup_host.py`);
- 15 guest containment control tests (`tests/test_guest_control.py`).

## Key Additions & Safety Controls

1. **Guest Containment Control (`containment/guest/guest_control.py`)**:
   - Manages and inspects `/etc/containment/mode`.
   - Fail-closed: defaults to `provisioning` mode if the mode file is absent or corrupt.
   - Enforces isolation: inspects `/proc/net/route` for zero default routes and `/sys/class/net` for zero active external interfaces before allowing experiment mode.
   - Symlinked to `/usr/local/bin/guest-control` and `/usr/local/bin/containment-guest-control`.

2. **Guest Propagation Service (`containment/guest/containment-experiment.service`)**:
   - Systemd unit with `ExecStartPre=/usr/local/bin/guest-control check-experiment-mode`.
   - Automatically disabled during provisioning to prevent auto-start.

3. **Unified Guest Provisioning & Image Cache Script (`containment/guest/provision.sh`)**:
   - Installs Python 3, Podman, `iproute`, `iputils`, `tcpdump`, deploys guest controls, and sets `/etc/containment/mode`.
   - Caches container images via `--cache-image` into local Podman store so experiment mode runs completely offline.

4. **Host Mode Enforcement (`containment/host/vm.py`)**:
   - Explicit `mode` support (`experiment` vs. `provisioning`). Default mode is strictly `experiment`.
   - In `experiment` mode: XML allows **zero** `<interface>` tags; any attached network interface is rejected at validation and prevents VM startup.
   - In `provisioning` mode: Allows exactly one approved virtio NAT network interface (`provisioning_network`).
   - `detach_provisioning_nic()`: Detaches the provisioning NIC and transitions the domain back to verified experiment mode.
   - `status`: Reports domain definition, disk existence, running state, active mode, and network isolation status.

5. **Host Setup Integration (`containment/host/setup_host.sh`)**:
   - Pre-configures the Fedora base image with guest containment controls, `/etc/containment/mode:experiment`, and disabled propagation service.
