# Internal Podman Topologies Plan
<!-- Issue #12: Reproducible Internal Podman Topologies -->

## Purpose

This directory contains declarative network topologies and lifecycle management tooling for the CS 585 Network Worm experiment environment.

All topologies execute under **rootless Podman** inside the Fedora Server guest VM as the unprivileged `experiment` user (UID 1001). Individual container nodes execute unprivileged as `nodeuser` (UID 1000).

---

## Planned Directory Structure

```text
containers/topologies/
├── __init__.py                     # Package exports for Python orchestration
├── README.md                       # This plan and architecture reference
├── manager.py                      # Loader, validator, CLI, and lifecycle manager
│
├── flat/
│   ├── README.md                   # Flat topology architecture and test plan
│   └── topology.toml               # 4 nodes on a single internal subnet (10.0.1.0/24)
│
└── segmented/
    ├── README.md                   # Segmented topology architecture and test plan
    ├── topology.toml               # Subnets A & B joined by a router boundary
    └── router/
        ├── README.md               # Router policy documentation
        ├── Containerfile           # Dual-homed router container definition
        └── entrypoint.sh           # Routing table setup and packet filtering rules
```

---

## Planned Topologies

### 1. Flat Topology (`flat/`)
- Single internal subnet: `10.0.1.0/24`.
- 4 nodes: `node-a`, `node-b`, `node-c`, `node-d`.
- DNS resolution enabled by container name.
- `--internal` flag enforced on bridge network (no external routing).

### 2. Segmented Topology (`segmented/`)
- Subnet A (`10.0.1.0/24`): `node-a`, `node-b`.
- Subnet B (`10.0.2.0/24`): `node-c`, `node-d`.
- Dual-homed router boundary (`10.0.1.1` and `10.0.2.1`).
- Configurable firewall policies (`drop`, `filter`, `allow`).

---

## Planned Security Invariants

1. All Podman networks created with mandatory `--internal` flag.
2. No `--privileged` container flags permitted.
3. No `--network host` flag permitted.
4. No host port publishing (`-p` / `--publish`) permitted.
5. All volume mounts must use `:Z` SELinux relabeling.
6. Execution restricted to rootless user `experiment` (UID 1001).
