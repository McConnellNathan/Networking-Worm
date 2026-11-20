# One observer container sits on every network

Nodes on different networks must all report to one observer, but routers deliberately block most traffic between networks. We give the observer one address on every network (host number 250, chosen automatically and rejected at load if anything else uses it), so every node reaches it directly and reporting never depends on a router's firewall rules.

## Considered Options

- **Route observer traffic through the routers.** Rejected: `diode` and `drop` routers would cut nodes off from the observer, so the firewall under study would also break the measurement.
- **An explicit `[observer]` table per topology.** Rejected as ten files of boilerplate for a value that can be derived.
- **One observer per network.** Rejected: an experiment would then have several histories to reconcile.

## Consequences

The observer is the only non-router member of several networks, so it must never become a path between them. It runs without `NET_ADMIN` and without IP forwarding, publishes no ports, and its HTTP control API listens on loopback only even though its report port listens on every network.
