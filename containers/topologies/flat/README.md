# Flat Internal Topology Plan
<!-- Issue #12: Reproducible Internal Podman Topologies -->

## Purpose

This directory defines the **Flat Internal Topology**, a single-subnet environment designed for baseline propagation and reachability testing of the benign experimental agent.

---

## Planned Architecture

```text
               +--------------------------------------+
               |       Internal Bridge: flat-net      |
               |       (10.0.1.0/24, --internal)      |
               +-------------------+------------------+
                                   |
        +------------+-------------+-------------+------------+
        |            |                           |            |
   +----+---+   +----+---+                  +----+---+   +----+---+
   | node-a |   | node-b |                  | node-c |   | node-d |
   | 10.0.1.10 | 10.0.1.11                 | 10.0.1.12 | 10.0.1.13
   +--------+   +--------+                  +--------+   +--------+
```

---

## Planned Specifications

### 1. Network: `flat-net`
- **Subnet**: `10.0.1.0/24`
- **Gateway**: `10.0.1.1`
- **Isolation Flag**: `--internal` (strictly enforced to prevent gateway reachability beyond the VM).
- **DNS Resolution**: Enabled so nodes can address each other by name (e.g., `node-a` can ping `node-b`).

### 2. Experimental Nodes
- Four identical containers instantiated from `experiment-node:latest`:
  - `node-a`: `10.0.1.10`
  - `node-b`: `10.0.1.11`
  - `node-c`: `10.0.1.12`
  - `node-d`: `10.0.1.13`
- Unprivileged in-container execution: `nodeuser` (UID 1000).
- Dedicated persistent log volumes for each node (`experiment-logs-<node>:/var/log/experiment:Z`).

---

## Planned Verification Steps

1. **Deploy**:
   ```bash
   python3 -m containers.topologies.manager deploy flat
   ```
2. **Verify Intra-Subnet Reachability**:
   - `node-a` pings `node-b` by hostname: expected SUCCESS.
   - `node-a` pings `node-c` and `node-d` by IP: expected SUCCESS.
3. **Verify External Isolation**:
   - `node-a` pings external IP (e.g. `8.8.8.8` or host): expected FAIL (network unreachable).
4. **Teardown**:
   ```bash
   python3 -m containers.topologies.manager teardown flat
   ```

