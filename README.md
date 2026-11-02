# Networking Worm

Course project for CS 585 (Computer Networks). This repository implements a benign worm propagation study running inside an isolated multi-tiered containment environment.

## Overview

The goal of this project is to model and analyze network worm propagation dynamics under controlled network conditions (flat subnets vs. segmented firewalled topologies) while ensuring experimental traffic is physically incapable of escaping onto physical or campus networks.

### Containment Strategy
1. **Host Hypervisor**: A headless Fedora Server VM running on KVM/QEMU managed by libvirt. In experiment mode, **zero virtual network interfaces** are attached (physically preventing packet egress).
2. **Guest Virtualization**: Inside the VM, experimental nodes run as **rootless Podman** containers under an unprivileged `experiment` user.
3. **Container Nodes**: Each node process runs under non-root credentials (`nodeuser`) on isolated internal virtual bridges without host networking or port publishing.

---

## Quick Start: Containment Testbed

Experiment lifecycle operations are run using the orchestrator scripts in `containment/`:

```bash
# 1. Start the testbed (runs preflight, verifies 0-NIC isolation, starts VM and internal topology)
python3 containment/start_network.py

# Launch with a segmented topology (two subnets connected by a boundary router)
python3 containment/start_network.py --topology segmented

# Check testbed status (VM state, 0-NIC isolation verification, active topology)
python3 containment/start_network.py --status

# Stop the testbed (graceful ACPI shutdown with automatic forced fallback)
python3 containment/stop_network.py

# Emergency force-stop immediately
python3 containment/stop_network.py --now

# Reset the testbed (archives run logs to experiments/runs/<timestamp>/ and restores gold snapshot)
python3 containment/reset_network.py

# First-time setup: automatically provision a fresh VM image offline
python3 containment/start_network.py --auto-provision
```

For full setup instructions, base image verification, and troubleshooting, see [containment/README.md](containment/README.md).

---

## Project Structure

```text
Networking-Worm/
├── containment/            # Host-side virtualization and containment management
│   ├── config/             # VM configuration (vm.toml)
│   ├── host/               # Hypervisor automation, preflight checks, isolation verifiers
│   ├── guest/              # Guest-side systemd units and containment scripts
│   ├── start_network.py    # Main entry point to verify isolation and launch VM
│   ├── stop_network.py     # Shutdown entry point
│   └── reset_network.py    # Log archiving and clean snapshot reset
│
├── containers/             # Container definitions and network topologies
│   ├── node/               # Experiment node image (Alpine + Python3 diagnostic tools)
│   └── topologies/         # Topology configurations (flat and segmented)
│
├── tests/                  # Unit and integration test suite
│
└── experiments/            # Experiment run logs and telemetry (created at runtime)
```

---

## Testing

Run the full unit test suite from the repository root:

```bash
python3 -m unittest discover -s tests -v
```

All host virtualization, libvirt connections, and command runners are safely mocked, so tests can run in any environment without KVM access or privileged permissions.

---

## Team Workflow

We use feature branches and Pull Requests to coordinate changes:

1. **Branch Naming**: `feature/<issue>-description`, `bugfix/<issue>-description`, `test/<issue>-description`.
2. **Local Testing**: Verify `python3 -m unittest discover -s tests` passes before opening a PR.
3. **Code Reviews**: All PRs into `main` require at least one teammate review.
4. **Merge Method**: Use **Squash and merge** to keep history on `main` clean.
