# Containment Architecture

This directory contains the containment testbed for the CS 585 benign network worm propagation study.
For how it fits into the whole system, see [docs/architecture.md](../docs/architecture.md); for running
and replaying experiments, see [docs/experiments.md](../docs/experiments.md).

The primary requirement is strict isolation: experimental traffic must never leak onto the physical host's network, the campus LAN, or the Internet.

## Multi-Tiered Isolation Architecture

```text
Physical Host (Linux / Ubuntu / Fedora / CachyOS-Arch, experimental)
│
└── KVM/QEMU Hypervisor (libvirt)
    │
    └── Fedora Server Guest VM
        │  Experiment Mode:
        │  - 0 external virtual NICs attached
        │  - No NAT / bridge / macvtap devices
        │  - No default gateway route
        │
        └── Rootless Podman (unprivileged 'experiment' user)
            │
            ├── Internal Subnet(s) (10.0.1.0/24, etc.)
            │   ├── node-a (nodeuser)
            │   ├── node-b (nodeuser)
            │   ├── node-c (nodeuser)
            │   └── node-d (nodeuser)
            │
            └── Routers between internal networks (firewall modes: filter, allow, diode, drop)
```

1. **Hypervisor Tier (Zero-NIC Isolation)**:
   In experiment mode, the VM has zero network interfaces defined in libvirt domain XML. Without a virtual NIC, the hypervisor allocates no TAP devices or packet buffers, making packet egress physically impossible.
2. **Guest Tier (Rootless Containers)**:
   Inside the Fedora Server guest, experiment containers run under rootless Podman as an unprivileged user (`experiment`, UID 1001).
3. **Container Tier (Least Privilege)**:
   Processes inside each container run as `nodeuser` (UID 1000) with non-root permissions and no `--privileged` or `--network host` access.

---

## Quick Start: Unattended Experiment

```bash
# Reset to gold snapshot -> verify isolation -> start VM -> guest runs the experiment and
# powers off -> copy the database out read-only -> merge into experiments/library.sqlite
# -> write the analysis output to ./output/<experiment name>/
python3 containment/run_experiment.py --topology flat      # or: make experiment TOPOLOGY=flat
# Without --topology a terminal gets a numbered list to pick from; a pipe or CI gets the
# list and a non-zero exit. --topology also takes a path to a topology TOML.

# The previous experiment's results were never copied out (for example the copy failed):
python3 containment/run_experiment.py --sync-only          # copy them out now
python3 containment/run_experiment.py --discard-unsynced   # or reset anyway and lose them
```

How it works:

- Provisioning enables `containment-experiment.service`. At every boot in experiment mode the
  unit first runs the fail-closed isolation gate, then `guest-control run-experiment`: run the
  configured topology, remove every container and network, power the VM off.
- Power-off is the host's "finished" signal. The host waits `join_timeout + duration +
  --boot-margin` seconds, then stops the VM itself and reports a failure.
- Results are read from the stopped disk with `virt-copy-out` (read-only). The host needs the
  libguestfs tools and read access to the VM disk.
- The command exits non-zero when isolation verification fails, when the VM does not power
  off in time, or when no experiment was recorded.

## Manual Operations (advanced)

`make experiment` (`run_experiment.py`) does all of this for you and is the supported way to
run an experiment. Use these scripts to inspect or debug the testbed step by step. They run
on the host.

### Start the Testbed
```bash
# Preflight, verify 0-NIC isolation, then boot the VM with this topology. The guest runs
# the experiment unattended and powers off. --topology is required.
python3 containment/start_network.py --topology segmented   # a folder name or a TOML path

# First-time provisioning through the old path (prefer: make provision)
python3 containment/start_network.py --topology flat --auto-provision
```

`start_network.py` does **not** copy results out of the VM. After a manual start, run
`python3 containment/run_experiment.py --sync-only` once the VM has powered off. It also has
development-only flags (`--allow-unprovisioned`, `--skip-isolation-check`,
`--mark-provisioned`). Never use them for a real experiment.

Provisioning saves a fingerprint of the baked-in files next to the gold snapshot
(`<vm>.provisioned.qcow2.inputs.json`). `python3 containment/provision_vm.py --check` reports
`[STALE]` with the changed files when the snapshot no longer matches the repository, and
`make experiment` then re-provisions before running. Topology TOMLs are not part of it.

### Inspect Status & Verify Isolation
```bash
# Print status (VM state, 0-NIC verification, topology)
python3 containment/start_network.py --status

# Output as JSON
python3 containment/start_network.py --status --json

# Run the stand-alone multi-layer isolation verification (--topology is required;
# --json, --output PATH and --skip-leakage-check are optional)
python3 containment/verify_isolation.py --topology flat

# Inside the guest: verify container topology isolation and peer connectivity
python3 containers/topologies/manager.py verify flat
```

### Stop the Testbed
```bash
# Graceful shutdown (ACPI shutdown, 5 s timeout by default via --timeout; falls back to forced stop)
python3 containment/stop_network.py

# Immediate forced shutdown (also -f / --force)
python3 containment/stop_network.py --now
```

### Reset the Testbed
```bash
# Archive previous run logs to experiments/runs/<timestamp>/ and restore the clean gold overlay
python3 containment/reset_network.py
python3 containment/reset_network.py --no-archive              # skip archiving
python3 containment/reset_network.py --archive-dir PATH        # archive somewhere else
```

Every script above also takes `--config PATH` (default `containment/config/vm.toml`).

---

## Host Setup and Preflight

### 1. Configuration
Settings are defined in `containment/config/vm.toml`:
```toml
[vm]
name = "fedora-server"
memory_mb = 4096
vcpus = 2
disk_size_gb = 30
base_image_path = "/var/lib/libvirt/images/Fedora-Server-Guest-Generic-44-1.7.x86_64.qcow2"
storage_dir = "/var/lib/libvirt/images/project_vms"
```

### 2. Prepare the Host
Download and verify the base Fedora Cloud/Server image:
```bash
python3 containment/host/setup_host.py \
  --image-url 'https://dl.fedoraproject.org/pub/fedora/linux/releases/44/Server/x86_64/images/Fedora-Server-Guest-Generic-44-1.7.x86_64.qcow2' \
  --sha256 '446c01f71e3c6cd3889af66fec927b8d1160b8e0744243d7861c2b8b2ddd3f0e'
```
This script installs QEMU/libvirt packages, sets up project storage permissions (`2771`), and verifies image checksums.

### 3. Run Preflight Checks
Before starting the VM, verify that the host meets all hardware and virtualization requirements:
```bash
python3 containment/host/preflight.py
```
Preflight checks:
- QEMU and KVM hardware acceleration (`/dev/kvm`).
- Active libvirt connection (`qemu:///system`).
- Sufficient available RAM and free storage space.
- Correct directory permissions and SELinux contexts.

---

## Containment Modes

The testbed operates in two mutually exclusive modes:

| Mode | Virtual NICs | Default Gateway | Allowed Purpose |
| :--- | :--- | :--- | :--- |
| **Provisioning** | 1 NAT NIC (`default`) | Yes | Downloading packages and caching container images during setup. Experiments are locked out. |
| **Experiment** | **0 (Zero)** | **None** | Running benign worm propagation trials. Completely isolated from external networks. |

`make provision` (`containment/provision_vm.py`) does not use provisioning mode. It bakes
everything into the disk with `virt-customize`, and only the temporary libguestfs appliance has
outbound access; the VM itself never gets a network interface. Provisioning mode remains for
low-level debugging.

To switch modes manually (if debugging low-level VM features):
```bash
# Temporarily attach NAT interface for guest updates:
python3 -m containment.host.vm set-mode provisioning

# Detach interface and return to safe isolated experiment mode:
python3 -m containment.host.vm detach-nic
```

---

## Troubleshooting

### `Requested operation is not valid: network 'default' is not active`
If starting the VM in provisioning mode fails because libvirt's default network is down:
```bash
virsh -c qemu:///system net-start default
virsh -c qemu:///system net-autostart default
```

### `crun: write to /proc/sys/net/ipv4/ping_group_range: Invalid argument`
In rootless containers, subordinate user namespaces map 65,536 IDs (0–65535). Writing an unmapped GID into ping_group_range fails with `EINVAL`. Ensure `/etc/containers/containers.conf.d/99-ping.conf` contains:
```toml
[containers]
default_sysctls = [
  "net.ipv4.ping_group_range=0 65534",
]
```

### `Cannot access storage file ... Permission denied`
If QEMU cannot read the disk image, rerun `setup_host.py` to reset directory permissions, or check traversal:
```bash
ls -ld /var/lib/libvirt/images/project_vms
namei -l /var/lib/libvirt/images/project_vms/fedora-server.qcow2
```
Directory mode should be `2771` with group ownership set to `libvirt`.
