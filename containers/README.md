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

`make provision` builds the images **on the host**, from the repository root, and saves them
to one archive that is copied into the guest at `/var/lib/containment/images.tar`. At every
experiment boot, after the isolation check, the guest loads that archive as the `experiment`
user before any container starts. Rootless Podman cannot build inside the virt-customize
chroot (see `docs/adr/0004-images-built-on-host-loaded-at-each-experiment-boot.md`).

The build context is the **project root**, because the image bakes in the messaging code
(`node.py`, `observer.py`, `protocol/`, `infections/`). To build by hand on the host:

```bash
podman build -f containers/node/Containerfile -t experiment-node:0.1.0 -t experiment-node:latest .
```

The same image runs every node and the observer. C infections are compiled in a build stage;
the running image contains no compiler.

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
├── picker.py                       # Numbered topology menu for `make experiment`
├── wizard.py                       # Interactive "create a new topology" wizard
│
├── flat/
│   └── topology.toml               # 4 nodes on a single internal subnet (10.0.1.0/24)
│
├── segmented/
│   ├── topology.toml               # Subnets A & B joined by a boundary router
│   └── router/
│       ├── Containerfile           # Dual-homed router container definition
│       └── entrypoint.py           # Routing table setup and packet filtering rules
│
├── dmz/
│   └── topology.toml               # 3-tier DMZ: External -> Outer Router -> DMZ -> Inner Router -> Internal
│
├── star/
│   └── topology.toml               # Hub-and-spoke star network with central monitoring hub and 3 branch spokes
│
├── chain/
│   └── topology.toml               # 4-subnet linear chain interconnected by 3 sequential routing hops
│
├── diode/
│   └── topology.toml               # Unidirectional data diode separating SCADA core from monitoring
│
├── ring/
│   └── topology.toml               # 4-subnet redundant mesh / cyclic ring with 4 routers
│
├── enterprise/
│   └── topology.toml               # Large campus network: Backbone, HR, Dev, Corp Services, Datacenter (14 nodes)
│
├── purdue/
│   └── topology.toml               # Purdue model ICS/SCADA architecture: Enterprise, IDMZ, Operations, Control Cell
│
└── random_mesh/
    └── topology.toml               # Large organic / random mesh: 6 subnets, 5 routers, 20 nodes with irregular cross-links
```

### 1. Flat Topology (`flat/`)
A single-subnet environment (`10.0.1.0/24`, `--internal` mandatory) designed for baseline reachability and propagation testing between `node-a` through `node-d` (`10.0.1.10`–`10.0.1.13`).

### 2. Segmented Topology (`segmented/`)
A partitioned multi-subnet environment joined by a dual-homed router (`boundary-router`):
- **Subnet A (`net-a`)**: `10.0.1.0/24` with `node-a` and `node-b`.
- **Subnet B (`net-b`)**: `10.0.2.0/24` with `node-c` and `node-d`.
- **Boundary Router**: Gateway routing packets between subnets with configurable firewall modes (`filter`, `drop`, `allow`, `diode`).

### 3. DMZ (Three-Tier Perimeter) Topology (`dmz/`)
Simulates enterprise multi-tier perimeters to evaluate pivoting from public DMZ services into internal crown jewels:
- **`external-net` (`10.0.1.0/24`)**: External entrypoints (`ext-client`, `ext-scanner`).
- **`outer-router`**: Filtered boundary permitting HTTP/HTTPS (`80, 443, 8080`).
- **`dmz-net` (`10.0.2.0/24`)**: Public-facing services (`dmz-web`, `dmz-proxy`).
- **`inner-router`**: Strict internal firewall permitting only database connections (`3306, 5432, 6379`).
- **`internal-net` (`10.0.3.0/24`)**: High-value internal targets (`int-app`, `int-db`, `int-vault`).

### 4. Hub-and-Spoke / Star Topology (`star/`)
Simulates branch offices or microservice clusters routed through a central monitoring hub:
- **`hub-net` (`10.0.10.0/24`)**: Central telemetry and authentication hub (`hub-collector`, `hub-auth`).
- **`hub-router`**: 4-interface router connecting hub to 3 spoke subnets (`spoke-a`, `spoke-b`, `spoke-c`).
- **Spokes**: Branch nodes cannot speak directly to each other without traversing the hub router.

### 5. Multi-Hop Linear Chain Topology (`chain/`)
Simulates wide-area or successive network boundaries to measure propagation speed and hop attenuation:
- **`chain-net-1` through `chain-net-4`**: 4 subnets connected in series by 3 sequential routers (`chain-router-1`, `chain-router-2`, `chain-router-3`).

### 6. Unidirectional Data Diode Topology (`diode/`)
Simulates industrial SCADA / ICS monitoring perimeters:
- **`scada-core` (`10.0.1.0/24`)**: Protected field devices (`scada-plc-1`, `scada-rtu-1`).
- **`diode-router`**: Stateful firewall allowing outbound telemetry from SCADA to Enterprise, but strictly blocking all inbound connection attempts.
- **`enterprise-mon` (`10.0.2.0/24`)**: Monitoring nodes (`mon-historian`, `mon-analyst`).

### 7. Cyclic Ring / Redundant Mesh Topology (`ring/`)
Simulates redundant, self-healing routing topologies:
- **4 Subnets, 4 Routers, 8 Nodes**: `ring-net-1` through `ring-net-4` arranged in a closed loop (`router-12`, `router-23`, `router-34`, `router-41`). Tests multi-path propagation and failover routing.

### 8. Large Enterprise Campus Topology (`enterprise/`)
Simulates a large-scale enterprise campus (14 nodes, 5 subnets, 2 routers):
- **`corp-backbone` (`10.0.100.0/24`)**: Core network with monitoring infrastructure (`noc-monitor`, `siem-collector`).
- **`workstations-hr` (`10.0.10.0/24`)**: HR workstations and shared printer.
- **`workstations-dev` (`10.0.20.0/24`)**: Development machines and build agent.
- **`corp-services` (`10.0.30.0/24`)**: Core services (Active Directory, DNS/mail, NAS).
- **`datacenter-secure` (`10.0.40.0/24`)**: Production database cluster and API server protected by `datacenter-firewall`.

### 9. Industrial Purdue Model Topology (`purdue/`)
Simulates critical infrastructure segmented under ISA-99 / IEC 62443 standard zones:
- **Level 4 Enterprise (`10.0.40.0/24`)**: Corporate business clients.
- **Industrial DMZ (`10.0.30.0/24`)**: IDMZ jump host and historian mirror behind `idmz-firewall`.
- **Level 3 Plant Operations (`10.0.20.0/24`)**: SCADA server, engineering workstation, and HMI console behind `ot-firewall`.
- **Level 1/2 Control Cell (`10.0.10.0/24`)**: PLC controllers and safety instrumented systems protected by `safety-gateway` diode.

### 10. Complex Organic / Random Mesh Topology (`random_mesh/`)
Simulates an organically evolved campus or autonomous system topology (20 nodes, 6 subnets, 5 multi-homed routers):
- **Irregular Cross-Links & Shortcuts**: `router-core` (3-way junction between Alpha, Bravo, Charlie), `router-bridge` (shortcut between Alpha and Delta), and `router-cross` (cross-link between Bravo, Delta, and Echo).
- **Chokepoint Firewall**: `router-gateway` protects high-value enclave Echo from Charlie.
- **Dead-End / Leaf Cul-de-Sac**: `router-edge` connects isolated remote branch Foxtrot to Delta.
- **20 Nodes**: Uneven node densities (4 in Alpha and Charlie, 3 in Bravo, Delta, Echo, and Foxtrot) providing rich multipath worm propagation graphs.

---

## Creating a Topology with the Wizard

Instead of writing `topology.toml` by hand, answer a few questions:

```bash
python3 -m containers.topologies.wizard               # writes containers/topologies/<name>/
python3 -m containers.topologies.wizard --root /tmp/t # writes /tmp/t/<name>/ instead
```

`make experiment` without `TOPOLOGY=` offers the same wizard as the last menu entry, **Create a new topology**, and runs the topology it writes straight away.

The wizard asks for:

- **Topology name**: the folder name. If the folder already exists, it asks before overwriting (default: no).
- **Description** and the **number of networks**.
- **For each network**: a name, a subnet (it suggests the next free `10.0.N.0/24`; any private IPv4 subnet of /24 or bigger that does not overlap an earlier one is accepted), the number of nodes, a node-name prefix (nodes are `<prefix>-1 … <prefix>-N`), and a link preset: `chain`, `ring`, `star` (first node is the hub), `mesh` or `full mesh`, `random` (each pair kept with probability *p*) or `manual` pairs.
- **Routers** (only with two or more networks; default none): how many, then for each one a name, the networks it joins (comma-separated, at least two), a firewall mode (`filter`, `allow`, `diode` or `drop`) and, for `filter`, the ports it lets through (default `8080, 5000`). A `diode` lets only the **first network listed** open connections.
- **Cross-network links** (only when there is a router): pairs of nodes on different networks, typed one pair per line, blank to finish. A pair is refused unless `link_is_routable` finds a router path that lets one of the two open a connection on the node port, so a link through a `drop` router, for example, is asked again.
- **Experiment settings**: `duration`, `infection`, the initially infected nodes, and whether background messages are on (with optional min and max intervals).

It fills in the rest the way the hand-written routed topologies (`segmented/`, `enterprise/`) do: router interfaces on `.1` to `.9` (in the order the routers were entered, at most nine per network), nodes from `.10` (at most 240 per network, so the observer keeps `.250`), the Podman gateway on `.254`, `experiment_id` equal to the topology name, and `internal = true` on every network, which is never asked. The router image only filters traffic, so the wizard also writes each network's static `routes`: one entry per subnet reachable through the routers, via this network's address of the first router on the shortest path, whatever that router's firewall mode. Routers do not follow these routes, so when a cross-network link passes through two or more routers, the wizard also writes router `routes` (see below) for each router the link's packets pass beyond its own networks. Topologies whose links cross at most one router get no router routes. A bad answer is asked again. The finished TOML is printed, checked with `validate_topology`, and written only when you confirm.

### Router `routes`

A router may list its own routes, in the same `"subnet,next_hop"` form as a network's (no metric):

```toml
[routers.router1]
interfaces = [
    { network = "A", ip = "10.0.1.1" },
    { network = "B", ip = "10.0.2.1" },
]
routes = ["10.0.3.0/24,10.0.2.2"]   # network C, via router2's address on B
```

A network's `routes` reach every container on it, routers included, and they are written for its nodes, so on a router they can point at the router itself. Once every router has all its interfaces connected, the manager runs `podman exec <router> ip route replace <subnet> via <next_hop>` for each router route. This replaces whatever the router inherited for that subnet, and `--dry-run` shows these commands. If one fails, the start stops and `run` removes the containers and networks as usual. Each route's subnet must be another network in the topology, not one the router sits on, and its next hop must be on one of the router's own networks. See `docs/adr/0007-routers-own-their-routes.md`.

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

# Run one whole experiment: start, wait for the observer to finish, always clean up
python3 -m containers.topologies.manager run flat

# Print the commands without running anything
python3 -m containers.topologies.manager run segmented --dry-run
```

### What runs in a topology

- **Nodes** run `node.py`. Each node dials and admits only the nodes it is linked to
  (`links` under `[topology]`). Two nodes without a link never connect.
- **One observer** container is placed on every network at host address `.250`. It starts the
  experiment when every node and link is up, ends it, and saves the history to the
  `experiment-observer-db` volume. It has no `NET_ADMIN`, no IP forwarding and no published
  ports, and its HTTP control API stays on loopback inside its container.
- Loading a topology rejects: non-internal or non-private networks, host networking, published
  ports, addresses outside their network, anything using a `.250` address, and links that are
  not routable: either no router path lets one end open a connection on the node port, or the
  networks' and routers' `routes` cannot carry packets both ways. The error names the link, the direction
  that fails and the node or router where packets stop.

