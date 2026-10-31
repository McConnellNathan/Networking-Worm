# Issue #12 Validation: Reproducible Internal Podman Topologies

## Overview

Defines declarative, reproducible internal container network topologies (**Flat** and **Segmented**) and lifecycle management tooling for the CS 585 Network Worm experiment testbed ([Issue #12](https://github.com/McConnellNathan/Networking-Worm/issues/12)).

---

## Automated Test Suite

Run from the repository root:

```bash
python3 -m unittest discover -s tests -v
bash -n containers/topologies/segmented/router/entrypoint.sh
```

The test suite contains **194 test methods** (all passing):

- 59 host preflight tests (`tests/test_preflight.py`);
- 74 VM manager tests (`tests/test_vm.py`);
- 21 host setup tests (`tests/test_setup_host.py`);
- 15 guest containment control tests (`tests/test_guest_control.py`);
- 9 container definition and security constraint tests (`tests/test_containerfile.py`);
- **16 topology loading, containment constraint, command generation, and lifecycle tests (`tests/test_topologies.py`)**.

---

## Key Additions & Topologies

### 1. Topology Manager (`containers/topologies/manager.py`)
- Declarative TOML loader and schema validator.
- Generates reproducible, deterministic Podman CLI invocations.
- Enforces containment invariants:
  - **`--internal` mandatory**: All bridge networks created with `--internal` flag (zero gateway access to host or external internet).
  - **Unprivileged execution**: Regular node containers run strictly as unprivileged `nodeuser` (UID 1000). No `--privileged`, no `--network host`.
  - **No external port publishing**: Prohibits `-p` / `--publish`.
  - **SELinux label enforcement**: All volume mounts must include `:Z` / `:z`.
  - **Subnet IP integrity**: Validates non-conflicting IP allocations within declared subnet CIDRs.
- Programmatic and CLI interface supporting: `validate`, `deploy`, `teardown`, `status`, and `verify`.

### 2. Flat Internal Topology (`containers/topologies/flat/`)
- Single private Podman network: `flat-net` (`10.0.1.0/24`, `--internal`).
- Four experimental nodes: `node-a` (`.10`), `node-b` (`.11`), `node-c` (`.12`), `node-d` (`.13`).
- Automatic container DNS resolution for seamless peer discovery by hostname.
- Dedicated persistent log volumes for each node (`experiment-logs-<node>:/var/log/experiment:Z`).

### 3. Segmented Topology with Controlled Router Boundary (`containers/topologies/segmented/`)
- Two distinct internal subnets:
  - Subnet A (`net-a`): `10.0.1.0/24` hosting `node-a` and `node-b`.
  - Subnet B (`net-b`): `10.0.2.0/24` hosting `node-c` and `node-d`.
- Dual-homed router/firewall container (`boundary-router`):
  - Interface on Subnet A: `10.0.1.1`
  - Interface on Subnet B: `10.0.2.1`
- Netavark cross-subnet static routes:
  - Subnet A nodes automatically route `10.0.2.0/24` via `10.0.1.1`.
  - Subnet B nodes automatically route `10.0.1.0/24` via `10.0.2.1`.
  - Regular nodes require zero elevated capabilities to traverse the router.
- Configurable firewall policies (`FIREWALL_MODE`):
  - **`drop`**: Complete inter-subnet isolation.
  - **`filter`**: Permits established sessions, ICMP ping, and designated ports (e.g. 8080, 5000), dropping and logging unauthorized traversals.
  - **`allow`**: Unrestricted inter-subnet routing.

### 4. Router Image Definition (`containers/topologies/segmented/router/`)
- Pinned `alpine:3.20.3` base image matching node container footprint.
- Installs `iptables`, `iproute2`, `python3`, `tcpdump`.
- Minimal privilege model: granted `CAP_NET_ADMIN` inside its own user namespace only (no host privileges).
- Persistent audit and packet logging to `/var/log/experiment/router.log`.

---

## CLI Usage Examples

Inside the Fedora Server guest VM (as the `experiment` user):

```bash
# Start flat topology
python3 containers/topologies/manager.py start flat

# Inspect running topology status
python3 containers/topologies/manager.py status flat

# Stop / clean up flat topology
python3 containers/topologies/manager.py stop flat

# Start segmented topology
python3 containers/topologies/manager.py start segmented

# Inspect segmented topology status
python3 containers/topologies/manager.py status segmented

# Stop / clean up segmented topology
python3 containers/topologies/manager.py stop segmented
```
