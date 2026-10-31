# Issue #11 Validation

## Overview

Configures rootless Podman execution on the Fedora Server guest and defines the pinned, reproducible container image for experimental nodes ([Issue #11](https://github.com/McConnellNathan/Networking-Worm/issues/11)).

---

## Automated Test Suite

Run from the repository root:

```bash
python3 -m unittest discover -s tests -v
bash -n containment/host/setup_host.sh
bash -n containment/guest/provision.sh
bash -n containers/node/entrypoint.sh
```

The test suite contains **178 test methods** (all passing):

- 59 host preflight tests (`tests/test_preflight.py`);
- 74 VM manager tests (`tests/test_vm.py`);
- 21 host setup tests (`tests/test_setup_host.py`);
- 15 guest containment control tests (`tests/test_guest_control.py`);
- 9 container definition and security constraint tests (`tests/test_containerfile.py`).

---

## Key Additions & Defense-in-Depth Controls

1. **Pinned Node Container Image (`containers/node/Containerfile`)**:
   - Pinned to `docker.io/library/alpine:3.20.3` (~50 MB footprint) for lightweight multi-node topology startup without memory pressure.
   - Installs `python3`, `iproute2`, `iputils`, `netcat-openbsd`, `curl`, `bash`.
   - Dedicated unprivileged user `nodeuser` (UID 1000, GID 1000). Active container user is enforced as `USER nodeuser:nodeuser`.
   - Persistent logging location `/var/log/experiment` declared as an OCI `VOLUME`.
   - Benign entrypoint script [`containers/node/entrypoint.sh`](file:///home/logan/Documents/School/Computer%20Networks%20-%20CS%20585/Networking-Worm/containers/node/entrypoint.sh).

2. **Dedicated Guest Rootless User (`experiment`)**:
   - Guest VM configures dedicated unprivileged user `experiment` (UID 1001, GID 1001, no `sudo` / `wheel` privileges).
   - Dedicated subordinate UID/GID mappings configured in `/etc/subuid` and `/etc/subgid`.
   - Systemd lingering enabled (`loginctl enable-linger experiment`) so rootless Podman containers remain active after console logout or headless start.

3. **Guest Provisioning Integration (`containment/guest/provision.sh`)**:
   - Automatically provisions `experiment` user, subuid/subgid maps, and enables linger.
   - Stages `containers/` into `/home/experiment/containers/` and builds `experiment-node:0.1.0` and `experiment-node:latest` directly into `experiment`'s rootless storage.
   - Images cached via `--cache-image` are cached into rootless storage for unprivileged offline access.

4. **Host Image Staging (`containment/host/setup_host.sh`)**:
   - Copies `containers/` directory into `/root/containers/` during base image customization so container definitions are available inside the VM during provisioning.

5. **Strict Runtime Security Constraints**:
   - No `--privileged` containers.
   - No `--network host`.
   - No host port publishing (`-p` / `--publish`).
   - Container root != host root. Container processes run as `nodeuser` (UID 1000) inside rootless Podman user `experiment` (UID 1001).

---

## Manual Verification in Guest VM

1. Start VM in provisioning mode:
   ```bash
   python3 -m containment.host.vm start --mode provisioning
   virsh -c qemu:///system console fedora-server
   ```
2. Run guest provisioning:
   ```bash
   bash /root/provision.sh
   ```
3. Test rootless Podman execution as `experiment` user:
   ```bash
   su - experiment
   podman images
   podman run --rm experiment-node:latest whoami
   # Expected output: nodeuser

   podman run --rm experiment-node:latest id
   # Expected output: uid=1000(nodeuser) gid=1000(nodeuser)

   podman run --rm experiment-node:latest python3 --version
   # Expected output: Python 3.12.x
   ```
4. Lock VM to experiment mode:
   ```bash
   # On host:
   python3 -m containment.host.vm stop
   python3 -m containment.host.vm detach-nic
   python3 -m containment.host.vm start --mode experiment
   virsh -c qemu:///system console fedora-server

   # Inside guest:
   guest-control check-experiment-mode
   su - experiment
   podman run --rm --network none experiment-node:latest ping -c 1 127.0.0.1
   ```

