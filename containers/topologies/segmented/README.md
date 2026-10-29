# Segmented Internal Topology Plan
<!-- Issue #12: Reproducible Internal Podman Topologies -->

## Purpose

This directory defines the **Segmented Internal Topology**, introducing subnets and an unprivileged router/firewall boundary to evaluate whether and how a benign worm can propagate across network perimeters.

---

## Planned Architecture

```text
+-----------------------+                        +-----------------------+
|  Subnet A: net-a      |                        |  Subnet B: net-b      |
| (10.0.1.0/24, internal)|                        | (10.0.2.0/24, internal)|
+-----------+-----------+                        +-----------+-----------+
            |                                                |
     +------+------+                                  +------+------+
     |             |                                  |             |
+----+---+    +----+---+                         +----+---+    +----+---+
| node-a |    | node-b |                         | node-c |    | node-d |
| 10.0.1.10   | 10.0.1.11                        | 10.0.2.10   | 10.0.2.11
+--------+    +----+---+                         +----+---+    +--------+
                   |                                  |
                   +----------------+-----------------+
                                    |
                        +-----------+-----------+
                        |   boundary-router     |
                        | (dual-homed container)|
                        | eth0 (A): 10.0.1.1    |
                        | eth1 (B): 10.0.2.1    |
                        +-----------------------+
```

---

## Planned Specifications

### 1. Subnets
- **Subnet A (`net-a`)**: `10.0.1.0/24`, internal-only, hosts `node-a` and `node-b`.
- **Subnet B (`net-b`)**: `10.0.2.0/24`, internal-only, hosts `node-c` and `node-d`.

### 2. Controlled Boundary Router (`boundary-router`)
- Connects to both `net-a` (`10.0.1.1`) and `net-b` (`10.0.2.1`).
- Acts as the default gateway for both subnets.
- Configurable firewall policies:
  - `drop`: Complete cross-subnet isolation.
  - `filter`: Allows established sessions and permitted ports (e.g. 8080, 5000) while logging blocked attempts.
  - `allow`: Unrestricted routing.

---

## Planned Verification Steps

1. **Deploy**:
   ```bash
   python3 -m containers.topologies.manager deploy segmented
   ```
2. **Verify Intra-Subnet Reachability**:
   - `node-a` pings `node-b`: SUCCESS.
   - `node-c` pings `node-d`: SUCCESS.
3. **Verify Controlled Cross-Subnet Isolation**:
   - In `drop` mode: `node-a` pings `node-c`: FAIL (blocked by router).
   - In `filter` mode: `node-a` attempts unauthorized connection to `node-c`: FAIL and logged in `router.log`.
4. **Teardown**:
   ```bash
   python3 -m containers.topologies.manager teardown segmented
   ```

