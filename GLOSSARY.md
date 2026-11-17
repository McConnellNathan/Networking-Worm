# Networking-Worm

The language of a benign worm-propagation study that runs inside an isolated VM. These terms describe what an experiment is made of and what it measures.

## Language

### Structure

**Topology**:
The complete description of one experimental setup: its networks, routers, nodes and links, plus the experiment settings.
_Avoid_: Layout, scenario, network (when the whole setup is meant)

**Network**:
One internal subnet that nodes and routers attach to. It never reaches outside the VM.
_Avoid_: Subnet (as a separate concept), bridge, segment

**Router**:
A member of two or more networks that forwards traffic between them according to its firewall mode.
_Avoid_: Gateway, firewall, boundary

**Node**:
One participant in an experiment that can be healthy or infected and exchanges messages with its linked nodes.
_Avoid_: Host, agent, peer (for the participant itself), container

**Link**:
A declared two-way relationship between two nodes that permits them to exchange messages. Two nodes without a link never connect, in either direction.
_Avoid_: Edge, connection, peering, route

**Observer**:
The single participant that watches every node, starts and ends the experiment, and records what happened. It never forwards traffic between networks.
_Avoid_: Controller, monitor, coordinator

### Behaviour

**Experiment**:
One execution of a topology from start to end, producing one recorded history that can be replayed.
_Avoid_: Run, trial, session

**Infection**:
The named, swappable behaviour that decides what a node does at the moment it becomes infected.
_Avoid_: Worm, payload, spread logic, strategy

**Initial infected node**:
A node the topology names to become infected at the moment the experiment starts.
_Avoid_: Patient zero, seed, source

**Replay**:
Viewing a finished experiment from its recorded history. It is the only way an experiment is viewed.
_Avoid_: Playback, live view
