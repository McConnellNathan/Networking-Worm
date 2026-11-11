# Experiment Node Containers

This directory contains container definitions and configuration templates for the experimental nodes used in the CS 585 Network Worm study.

---

## Containment Architecture & Defense-in-Depth

The experimental nodes run within a multi-tiered containment boundary:

1. **Outer Boundary (Host Virtualization)**:
   The experiment executes inside a headless Fedora Server VM managed by libvirt/KVM. In `experiment` mode, all external virtual network interfaces and routes on the VM are completely disabled and verified.
2. **Inner Boundary (Rootless Podman)**:
   Inside the Fedora Server guest VM, individual nodes run as isolated OCI containers using **rootless Podman** under the unprivileged guest user `experiment` (UID 1001).
3. **Container Boundary (Unprivileged In-Container User)**:
   Within each container, the process runs as `nodeuser` (UID 1000, GID 1000).

```
+--------------------------------------------------------------------+
| Host Machine (Ubuntu/Debian)                                       |
|                                                                    |
|   +------------------------------------------------------------+   |
|   | Fedora Server Guest VM (KVM / QEMU)                        |   |
|   | Containment Mode: 'experiment' (Zero external NICs)        |   |
|   |                                                            |   |
|   |   Guest User: experiment (UID 1001, unprivileged)          |   |
|   |   Rootless Podman                                          |   |
|   |                                                            |   |
|   |   +---------------------+        +---------------------+   |   |
|   |   | Container: node-a   |        | Container: node-b   |   |   |
|   |   | User: nodeuser      | <----> | User: nodeuser      |   |   |
|   |   | Image:              |        | Image:              |   |   |
|   |   | experiment-node     |        | experiment-node     |   |   |
|   |   +---------------------+        +---------------------+   |   |
|   |                                                            |   |
|   +------------------------------------------------------------+   |
+--------------------------------------------------------------------+
```

---

## Strict Runtime Security Rules

To ensure experiments remain safe and contained:

* **No Privileged Containers**: Never pass `--privileged`.
* **No Host Networking**: Never pass `--network host`. Containers must communicate only over dedicated internal container networks (configured in Issue #12).
* **No Host Port Publishing**: Never pass `-p` or `--publish`. The guest VM should not expose container listening ports on any external interfaces.
* **No Container Root**: Containers must execute as `USER nodeuser`. The container root user does not map to host root.
* **Controlled Mounts**: Mounts are restricted to experiment logs (`/var/log/experiment`), agent scripts (`/app/agent`), and configuration files (`/app/config`). Always use the `:Z` SELinux relabeling flag when mounting host directories into rootless containers.

---

## Container Image Specification

The node image is defined in `containers/node/Containerfile`:

- **Base Image**: Pinned `alpine:3.20.3` (~50 MB compressed) for minimal memory and disk footprint across multi-node topologies.
- **Installed Packages**:
  - `python3`: Runtime for future agent scripts (Issue #15).
  - `iproute2`: Provides `ip` utility for routing and interface inspection.
  - `iputils`: Provides `ping` utility for reachability tests.
  - `netcat-openbsd`: Basic TCP/UDP testing and port probing.
  - `curl`: HTTP/REST communication testing.
  - `bash`: Diagnostic shell.
- **Directory Layout**:
  - `/app/agent`: Working directory for worm propagation code.
  - `/app/config`: Directory for runtime configuration.
  - `/var/log/experiment`: Persistent logging location (declared as a `VOLUME`).
- **Default Entrypoint**: `containers/node/entrypoint.py`, which initializes logging and launches `/app/agent/node_agent.py` if present, or stands by in idle mode.

---

## Building and Running the Image

### Building the Image

Inside the Fedora Server guest (as the `experiment` user):

```bash
cd /home/experiment/containers/node
podman build -t experiment-node:0.1.0 -t experiment-node:latest .
```

Or from the repository root:

```bash
podman build -t experiment-node:0.1.0 -t experiment-node:latest containers/node
```

### Verifying Security Constraints

Verify that the container runs as `nodeuser` (UID 1000):

```bash
podman run --rm experiment-node:latest whoami
# Output: nodeuser

podman run --rm experiment-node:latest id
# Output: uid=1000(nodeuser) gid=1000(nodeuser)
```

Verify Python and networking diagnostic tools:

```bash
podman run --rm experiment-node:latest python3 --version
# Output: Python 3.12.x

podman run --rm experiment-node:latest ip --version
# Output: ip utility, iproute2-ss...

# Offline loopback ping (uses unprivileged ICMP socket in 0-65534 group range)
podman run --rm --network none experiment-node:latest ping -c 1 127.0.0.1
```

> **Rootless ICMP Ping & User Namespaces**:
> In rootless Podman, non-root users (`nodeuser`) send ping packets via ICMP datagram sockets (`SOCK_DGRAM`) rather than raw sockets. The guest provisioning script configures `/etc/containers/containers.conf.d/99-ping.conf` with `net.ipv4.ping_group_range = "0 65534"`. This maps cleanly within the rootless user namespace's 65,536 subordinate IDs and allows `nodeuser` (GID 1000) to ping without requiring elevated host privileges.

Run in standby mode with an isolated logging volume:

```bash
podman run -d \
  --name node-1 \
  --network none \
  -v experiment-logs:/var/log/experiment:Z \
  experiment-node:latest
```

---

## Internal Podman Topologies

All topologies execute under **rootless Podman** inside the Fedora Server guest VM as the unprivileged `experiment` user (UID 1001). Individual container nodes execute unprivileged as `nodeuser` (UID 1000).

```text
containers/topologies/
├── __init__.py                     # Package exports
├── manager.py                      # Declarative runner, validator, and CLI
│
├── flat/
│   └── topology.toml               # 4 nodes on a single internal subnet (10.0.1.0/24)
│
└── segmented/
    ├── topology.toml               # Subnets A & B joined by a boundary router
    └── router/
        ├── Containerfile           # Dual-homed router container definition
        └── entrypoint.py           # Routing table setup and packet filtering rules
```

### 1. Flat Topology (`flat/`)
A single-subnet environment (`10.0.1.0/24`, `--internal` mandatory) designed for baseline reachability and propagation testing between `node-a` through `node-d` (`10.0.1.10`–`10.0.1.13`).

### 2. Segmented Topology (`segmented/`)
A partitioned multi-subnet environment joined by a dual-homed router (`boundary-router`):
- **Subnet A (`net-a`)**: `10.0.1.0/24` with `node-a` and `node-b`.
- **Subnet B (`net-b`)**: `10.0.2.0/24` with `node-c` and `node-d`.
- **Boundary Router**: Gateway routing packets between subnets with configurable firewall modes (`filter`, `drop`, `allow`).

---

## Topology Lifecycle Operations

Topologies are managed automatically from the host via `containment/start_network.py` and `containment/reset_network.py`. For manual inspection inside the guest:

```bash
# Start a topology
python3 -m containers.topologies.manager start flat
python3 -m containers.topologies.manager start segmented

# Inspect running topology
python3 -m containers.topologies.manager status flat

# Stop a topology
python3 -m containers.topologies.manager stop flat
```

