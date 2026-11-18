# Nodes may use only loopback and the addresses they were started with

The messaging code originally refused every non-loopback address, which kept it safe but made it impossible to run one node per container. We replaced the blanket rule with an allowlist: a process may use loopback, plus only the literal private IPv4 addresses named on its own command line, which the topology manager generates from the topology file. Names are never resolved, public addresses can never be allowlisted, and the default is still loopback only.

## Considered Options

- **Accept any private address.** Simpler, but a bug or a swapped-in infection could then dial any container in the VM. The allowlist keeps "no link, no connection" true at the socket level, not only in configuration.
- **Keep loopback only and share one network namespace.** Would remove routers and firewalls from the experiment, which are the thing being studied.

## Consequences

Without a trusted context a node's ID is self-declared, so the per-node admission list is a correctness guard, not authentication.
