# Containment Architecture

This directory documents the proposed containment architecture for the CS 585 Networking-Worm project.

The goal is to run a **benign propagation experiment** in a small, reproducible network while ensuring experimental traffic cannot reach the physical CS host's LAN or the Internet.

Implementation work is tracked by the containment epic: #6.

## Architecture

```text
Physical CS machine (Ubuntu/Linux)
|
+-- KVM/QEMU + libvirt
    |
    `-- Fedora Server experiment VM
        |   Experiment mode:
        |   - no external virtual NIC
        |   - no NAT
        |   - no bridge to host/campus LAN
        |   - no Internet/default external route
        |
        `-- rootless Podman
            |
            +-- internal experiment network(s)
            |   +-- node-a
            |   +-- node-b
            |   +-- node-c
            |   `-- node-d
            |
            `-- optional internal router/firewall boundary
                for segmentation experiments
```

The physical host may run Ubuntu while the VM runs Fedora Server. The host and guest distributions do not need to match.

## Why KVM/QEMU + libvirt?

KVM provides Linux hardware-assisted virtualization, QEMU provides the virtual hardware, and libvirt provides the management API used by the project.

The project will use **Python libvirt bindings** so VM creation, inspection, startup, shutdown, and safety checks can be automated rather than performed manually through a GUI.

The intended host-side workflow is approximately:

```bash
python containment/start_network.py
python containment/stop_network.py
python containment/reset_network.py
```

`start_network.py` must perform containment checks before the experiment VM is allowed to start.

## Guest OS

The outer guest will use **Fedora Server**.

Fedora Server is appropriate because the VM is intended to be a small, headless containment environment rather than a desktop. It provides the Linux networking stack, systemd, Python, Podman, and packet-analysis tools needed for the project without requiring a graphical desktop.

Initial resource target:

```text
vCPUs:  2
RAM:    4 GiB
Disk:   20-30 GiB
```

These values are starting defaults and should remain configurable.

## Provisioning mode vs. experiment mode

Provisioning and experimentation are intentionally separate states.

### Provisioning mode

Provisioning may temporarily require package/network access to install Fedora updates, Python, Podman, tools, or container images. The benign propagation service must remain disabled during this phase.

### Experiment mode

Before any propagation test begins, the provisioning/external interface must be detached.

The preferred experiment-mode state is for the Fedora VM to have **no external virtual NIC attached at all**. Because all experimental hosts live as containers inside the VM, the VM itself does not require Internet or campus-LAN connectivity to perform the experiment.

The experiment must not use:

- libvirt NAT networking;
- a bridged adapter to the host/campus LAN;
- macvtap/direct attachment to a physical interface;
- host networking for containers;
- an external default route.

The physical host controls the VM through libvirt rather than through an SSH network connection to the guest.

## Containment layers

The project uses defense in depth.

### 1. VM boundary

The Fedora Server VM is the primary containment boundary. In experiment mode it has no external network interface capable of reaching the host LAN or Internet.

### 2. Rootless Podman

Experimental hosts are rootless Podman containers running inside the Fedora VM.

Normal node containers must not use:

- `--privileged`;
- `--network host`;
- externally published ports;
- unnecessary Linux capabilities;
- broad host filesystem mounts.

Containers share the Fedora guest's Linux kernel, which is why the outer VM remains the stronger isolation boundary.

### 3. Application restrictions

The propagation program is a **benign emulator**, not a real exploit-driven worm.

Each container starts with the same Python agent already installed. Infection is represented by a state transition and a defined network message.

The agent must not:

- exploit vulnerabilities;
- copy executable code between systems;
- execute remote shell commands;
- use credentials or passwords to spread;
- scan arbitrary external address space.

The agent should enforce configured experiment CIDR(s) and/or explicit peer lists as an additional safeguard.

### 4. Verification

Configuration names such as "private" or "internal" are not sufficient proof of isolation.

Before starting an experiment, the project should verify:

- the VM domain has no external NIC attached;
- no NAT/bridge/direct interface is configured for experiment mode;
- the guest has no external/default route;
- containers cannot reach addresses outside the experimental ranges;
- normal containers do not use host networking or published ports;
- a harmless connectivity test produces no experiment traffic on the physical host's external interface.

A failed or inconclusive isolation check must prevent the experiment from starting.

## Internal Podman networks

The first topology should be a flat network:

```text
node-a  node-b  node-c  node-d
   \      |       |      /
      internal flat network
```

The second topology should introduce segmentation:

```text
subnet A                     subnet B
node-a --- node-b      node-c --- node-d
         \              /
          controlled
       routing/firewall
          boundary
```

The same normal node image should be reusable across topologies. Topology should be configuration rather than hard-coded application behavior.

Use container DNS names such as `node-a` and `node-b` where practical instead of coupling the agent to one set of fixed IP addresses.

## Benign propagation model

A node begins in one of two states:

```text
susceptible
infected
```

A seed node begins infected. An infected node may send the experiment's defined infection message to configured peers that are inside the allowed experimental address space.

```text
node-a (infected)
      |
      | benign TCP message
      v
node-b (susceptible -> infected)
      |
      v
node-b begins its configured propagation attempts
```

This gives the project real TCP/UDP networking behavior without implementing remote exploitation or executable transfer.

Useful measurements include:

- infection timestamp per node;
- connection attempts and results;
- infected-host count over time;
- time to a chosen infection threshold;
- systems reached;
- effects of segmentation/firewall rules;
- VM/container CPU and memory utilization where relevant.

## Proposed repository structure

```text
Networking-Worm/
|
+-- containment/
|   +-- README.md
|   +-- start_network.py
|   +-- stop_network.py
|   +-- reset_network.py
|   +-- verify_isolation.py
|   +-- host/
|   |   +-- preflight.py
|   |   `-- vm.py
|   `-- config/
|       `-- vm.toml
|
+-- containers/
|   +-- node/
|   |   `-- Containerfile
|   `-- topologies/
|       +-- flat/
|       `-- segmented/
|
+-- agent/
|   `-- worm_agent.py
|
+-- results/
|   `-- .gitkeep
|
`-- README.md
```

The exact layout may evolve during implementation, but safety and isolation logic should remain separate from the propagation-agent code.

## Startup sequence

```text
start_network.py
      |
      +-- run host preflight
      |
      +-- create VM if needed
      |
      +-- confirm provisioning complete
      |
      +-- inspect libvirt domain XML
      |
      +-- FAIL if any external VM NIC is attached
      |
      +-- run/record isolation checks
      |
      +-- start Fedora VM
      |
      `-- guest locally starts the rootless Podman environment
```

Do not use SSH from the host as the normal experiment-start mechanism. This keeps the outer VM disconnected while still allowing the host to control VM lifecycle through libvirt.

## Reset strategy

Between trials, recreate the experiment containers/networks or restore a known clean VM/container state so prior infection state does not leak into later trials.

Each run should receive a unique run ID and store the topology, configuration, isolation result, timestamps, and event logs needed to reproduce or analyze the run.

## Work items

- #7 — Python KVM/libvirt host preflight
- #8 — Fedora Server VM creation with Python + libvirt
- #9 — Fedora provisioning and provisioning/experiment separation
- #10 — VM network isolation and fail-closed startup
- #11 — Rootless Podman and experiment-node image
- #12 — Reproducible internal Podman topologies
- #13 — Python start/stop/reset orchestration
- #14 — Isolation verification and safety tests
- #15 — Benign Python propagation agent
- #16 — Run logging, metadata, and reset behavior

## Documentation

### KVM / QEMU / libvirt

- libvirt Python bindings: https://libvirt.org/python.html
- libvirt domain XML: https://libvirt.org/formatdomain.html
- libvirt network XML: https://libvirt.org/formatnetwork.html
- libvirt storage: https://libvirt.org/storage.html
- QEMU system documentation: https://www.qemu.org/docs/master/system/introduction.html

### Fedora Server

- Fedora Server documentation: https://docs.fedoraproject.org/en-US/fedora-server/
- Fedora Server download: https://fedoraproject.org/server/download

### Podman

- Podman documentation: https://podman.io/docs
- rootless Podman tutorial: https://github.com/containers/podman/blob/main/docs/tutorials/rootless_tutorial.md
- Podman networks: https://docs.podman.io/en/latest/markdown/podman-network.1.html
- Podman network creation: https://docs.podman.io/en/latest/markdown/podman-network-create.1.html
- Podman systemd/Quadlet: https://docs.podman.io/en/latest/markdown/podman-systemd.unit.5.html

### Python

- Python `socket`: https://docs.python.org/3/library/socket.html
- Python `ipaddress`: https://docs.python.org/3/library/ipaddress.html
- Python `logging`: https://docs.python.org/3/library/logging.html

## Safety rule

**No propagation test should run until the isolation checks pass and the Fedora experiment VM has no external network interface capable of reaching the host LAN or Internet.**
