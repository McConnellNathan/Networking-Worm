# Topologies

A **topology** is one experimental setup: its networks, routers, nodes and links, plus the
experiment settings. Each one is a folder here holding a `topology.toml`. The folder name is
what you pass to `make experiment TOPOLOGY=<name>`. Terms are defined in
[GLOSSARY.md](../../GLOSSARY.md).

There are two ways to make one:

1. [**The wizard**](#creating-a-topology-with-the-wizard) asks questions and writes a valid
   TOML. Start here.
2. [**By hand**](#writing-a-topology-by-hand) gives full control, for example to rename nodes
   or edit a wizard-made file.

Topology files are uploaded to the VM before every boot, so a new or edited topology needs no
`make provision`.

## Shipped topologies

| Folder | Networks | Nodes | Routers | Shape |
| --- | --- | --- | --- | --- |
| `flat` | 1 | 50 | 0 | Baseline: one unsegmented network (50 nodes) |
| `segmented` | 2 | 50 | 1 | Two networks behind one filtering router (25 nodes per subnet) |
| `diode` | 2 | 50 | 1 | A data diode: SCADA core (25) to enterprise monitoring (25) |
| `dmz` | 3 | 54 | 2 | External (18) → DMZ (18) → internal (18), behind outer and inner routers |
| `star` | 4 | 56 | 1 | Hub-and-spoke: central hub (14) and three branch spokes (14 each) |
| `chain` | 4 | 52 | 3 | Four networks in a line; links cross up to three routers (13 per hop) |
| `ring` | 4 | 52 | 4 | Four networks in a loop, so there are redundant paths (13 per segment) |
| `purdue` | 4 | 56 | 3 | Purdue ICS model: Enterprise, IDMZ, Operations, Control Cell (14 each) |
| `enterprise` | 5 | 60 | 2 | Campus: backbone (10), HR (12), Dev (14), services (12), datacenter (12) |
| `random_mesh` | 6 | 60 | 5 | Irregular mesh across 6 zones (10 per zone) with shortcuts and chokepoints |

[containers/README.md](../README.md#internal-podman-topologies) describes each one in more
detail.

## Creating a topology with the wizard

```bash
make experiment                                   # pick "Create a new topology" from the list
python3 -m containers.topologies.wizard           # or run the wizard on its own
python3 -m containers.topologies.wizard --root /tmp/t   # write /tmp/t/<name>/ instead
```

From `make experiment`, the wizard is the last entry in the topology list. The topology it
writes runs straight away. On its own, it only writes the file. Run that file later with
`make experiment TOPOLOGY=<name>`.

Every question shows its default in `[brackets]`. Press Enter to accept it. A bad answer is
asked again.

1. **Topology name**: the folder name. If the folder already exists, the wizard asks before
   overwriting it (default: no).
2. **Description**, then the **number of networks**.
3. **For each network:**
   - a name (default `netN`)
   - a subnet: it suggests the next free `10.0.N.0/24`. Any private IPv4 subnet of /24 or
     bigger that does not overlap an earlier one is accepted
   - the number of nodes (1–240)
   - a node-name prefix: nodes are named `<prefix>-1` … `<prefix>-N`
   - a **link preset** for links within the network:
     - `chain`
     - `ring`
     - `star` (the first node is the hub)
     - `mesh` (every pair)
     - `random` (each pair kept with probability *p*)
     - `manual` (you type the pairs)
4. **Routers** (only with two or more networks; default none). How many, then for each one:
   - a name
   - the networks it joins (comma-separated, at least two)
   - a firewall mode: `filter`, `allow`, `diode` or `drop` (see [Routers](#routers))
   - for `filter`, the ports it lets through (default `8080, 5000`)
5. **Cross-network links** (only when there is a router): pairs of nodes on different
   networks, one pair per line, blank to finish. A pair that no router path can carry, for
   example one through a `drop` router, is asked again.
6. **Experiment settings**:
   - `duration` in seconds
   - the **infection** (the registered names, currently `none`, `flood` and `flood-c`)
   - the **initially infected nodes** (comma-separated)
   - whether **background messages** are on, with optional min and max intervals
7. The wizard prints the finished TOML, validates it, and asks **Write?** before saving
   `containers/topologies/<name>/topology.toml`. Cancelling writes nothing.

The wizard fills in the rest:

- router interfaces on `.1`–`.9` (in the order the routers were entered)
- nodes from `.10`
- the Podman gateway on `.254`; `.250` is kept free for the observer
- `experiment_id` set to the topology name
- `internal = true` on every network (never asked)
- each network's static `routes`
- router `routes` where a link's packets cross two or more routers (see
  [Router routes](#router-routes))

## Writing a topology by hand

Copy an existing folder (`segmented/` is the smallest one with a router) and edit it, or start
from this minimal example. It has two networks, a filtering router, and one link that crosses
it:

```toml
# containers/topologies/my-topology/topology.toml

[topology]
name = "my-topology"
description = "Two networks behind a filtering router"
links = [["a-1", "a-2"], ["a-2", "b-1"]]   # two-way; no link, no connection
infection = "flood"                        # a registered infection name
initial_infected = ["a-1"]                 # infected when the experiment starts
duration = 60                              # seconds; ends earlier if every node is infected

[networks.net-a]
subnet = "10.0.1.0/24"
gateway = "10.0.1.254"
routes = ["10.0.2.0/24,10.0.1.1"]          # reach net-b via the router's net-a address
internal = true

[networks.net-b]
subnet = "10.0.2.0/24"
gateway = "10.0.2.254"
routes = ["10.0.1.0/24,10.0.2.1"]
internal = true

[nodes.a-1]
network = "net-a"
ip = "10.0.1.10"

[nodes.a-2]
network = "net-a"
ip = "10.0.1.11"

[nodes.b-1]
network = "net-b"
ip = "10.0.2.10"

[routers.edge]
firewall_mode = "filter"
allowed_ports = [5000]                     # the node port must cross for the link to work
interfaces = [
    { network = "net-a", ip = "10.0.1.1" },
    { network = "net-b", ip = "10.0.2.1" },
]
```

Check it without a VM, then run it:

```bash
python3 containers/topologies/manager.py run my-topology --dry-run   # validates, prints the podman commands
make experiment TOPOLOGY=my-topology
```

`--dry-run` only prints the commands and runs nothing. A topology that fails validation is
also listed as `Skipping invalid topology ...` in the `make experiment` menu.

### `[topology]`: experiment settings

| Key | Required | Meaning |
| --- | --- | --- |
| `name` | no | The topology label the observer records, used in the default experiment name. Normally the folder name |
| `description` | no | Shown in the `make experiment` list |
| `experiment_id` | no | Label passed to every container (default `"default"`) |
| `links` | no | Pairs of node names (default none). Two-way. Two nodes without a link never connect |
| `infection` | no | A registered infection name (default `none`). See [infections/CONTRIBUTING.md](../../infections/CONTRIBUTING.md) |
| `initial_infected` | no | Node names infected when the experiment starts |
| `duration` | no | Seconds the experiment runs (default 60). It ends earlier if every node is infected |
| `join_timeout` | no | Seconds to wait for every node and link before aborting (default 60) |
| `port` | no | The port every node listens on (default 5000) |

### `[topology.background_messages]`

Optional. Each node sends benign chat text to a random linked node as soon as the experiment
starts, then every 0.5–2 seconds by default. These messages never change health.

```toml
[topology.background_messages]
enabled = true        # false sends none
min_interval = 2      # seconds; 0 < min_interval <= max_interval
max_interval = 8
```

Any other key is an error.

### `[networks.<name>]`

| Key | Meaning |
| --- | --- |
| `subnet` | A private IPv4 subnet. Required |
| `gateway` | The Podman gateway address (by convention `.254`) |
| `routes` | `"subnet,next_hop[,metric]"` entries given to every container on this network |
| `internal` | Must be `true` (or left out). A non-internal network is rejected |

The observer joins every network at `.250`, so no node or router may use that address, and the
subnet must be large enough to have one.

### `[nodes.<name>]`

| Key | Meaning |
| --- | --- |
| `network` | The network the node sits on |
| `ip` | Its address, inside that network's subnet |
| `image` | Default `experiment-node:latest` |
| `hostname` | Default: the node name |
| `volumes` | Each must end in `:Z` or `:z` (SELinux relabelling) |
| `environment` | Extra environment variables |

Node names may use letters, digits, `-`, `_` and `.`. The name `observer` is reserved.

### Routers

A router can be written in any of three forms: one `[router]` table, named
`[routers.<name>]` tables (the name defaults to the table key), or a `[[routers]]` list.

| Key | Meaning |
| --- | --- |
| `name` | Router name (default: the `[routers.<name>]` key, otherwise `router`) |
| `interfaces` | `[{ network = "...", ip = "..." }, ...]`, one per network it joins |
| `firewall_mode` | `filter`, `allow`, `diode` or `drop` |
| `allowed_ports` | For `filter`: the ports that cross (default `[8080, 5000]`) |
| `routes` | The router's own routes, `"subnet,next_hop"` (see below) |
| `image`, `volumes` | As for nodes (default image `boundary-router:latest`) |

| Mode | What crosses |
| --- | --- |
| `allow` | Everything |
| `filter` | Only connections to `allowed_ports` |
| `diode` | Only connections opened from the **first-listed** interface's network |
| `drop` | Nothing |

A link is valid only if some router path lets one of its two nodes open a connection on the
node `port`. Packets must also be able to travel both ways over the networks' and routers'
`routes`. Otherwise loading the topology fails, and the error names the link, the direction,
and the node or router where packets stop.

### Router routes

A network's `routes` reach every container on it, routers included, and they are written for
the network's nodes. On a router they can therefore point back at the router itself. When a
link crosses two or more routers, give each router its own routes, in the network form without
a metric:

```toml
[routers.router1]
interfaces = [
    { network = "A", ip = "10.0.1.1" },
    { network = "B", ip = "10.0.2.1" },
]
routes = ["10.0.3.0/24,10.0.2.2"]   # network C, via router2's address on B
```

Once every router has all its interfaces, the manager runs
`podman exec <router> ip route replace <subnet> via <next_hop>` for each route. `--dry-run`
shows these commands. Each route's subnet must be another network in the topology that the
router does not sit on, and its next hop must be on one of the router's own networks. The
reasoning is in
[ADR 0007](../../docs/adr/0007-routers-own-their-routes.md).

### What loading a topology rejects

`validate_topology()` in [manager.py](manager.py) runs whenever a topology is loaded. It
rejects:

- non-internal or non-private networks
- host networking or published ports
- volumes without `:Z`
- addresses outside their network, or on the observer's `.250`
- the node name `observer`, or bad node names
- router routes to an unknown network or to the router's own network, or with a next hop
  off its networks
- `port`, `duration` or `join_timeout` out of range
- unknown keys under `background_messages`
- unroutable links
- unknown `initial_infected` nodes
- an unknown `infection`

Address rules are explained in [ADR 0001](../../docs/adr/0001-topology-address-allowlist.md).
