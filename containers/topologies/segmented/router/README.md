# Segmented Boundary Router & Firewall Plan
<!-- Issue #12: Reproducible Internal Podman Topologies -->

## Purpose

This directory defines the **Controlled Boundary Router & Firewall** bridging Subnet A (`10.0.1.0/24`) and Subnet B (`10.0.2.0/24`) in the segmented topology.

---

## Planned Architecture

- **Interfaces**:
  - `eth0`: Attached to `net-a` with IP `10.0.1.1`.
  - `eth1`: Attached to `net-b` with IP `10.0.2.1`.
- **Packet Forwarding**:
  - Enabled within the container's network namespace (`net.ipv4.ip_forward = 1`).
  - No connection to host or outside network (both attached networks are `--internal`).

---

## Planned Firewall Modes

1. **`drop`**:
   - Total isolation between subnets.
   - Evaluates whether worm propagation is fully contained by perimeter boundaries.
2. **`filter`** (Default):
   - Stateful packet filtering.
   - Permits configured ports (e.g., HTTP/API ports 8080, 5000) and drops/logs unauthorized traffic.
   - Evaluates perimeter inspection and targeted traversal.
3. **`allow`**:
   - Unrestricted routing between subnets.
   - Evaluates multi-hop propagation dynamics.

---

## Planned Logging

- All forwarding decisions and packet drops will be logged with UTC timestamps to `/var/log/experiment/router.log`.
