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

**Event log**:
The recorded events of an experiment, in order, up to the current moment of its replay.
_Avoid_: Chat log, logs window, timeline

**Experiment name**:
The unique, human-chosen label for one experiment. It defaults to the topology and the start time, and it can be changed later. No two experiment names may share an output folder.
_Avoid_: Run name, title, experiment ID (the ID never changes)

**Library**:
Every finished experiment available for replay, each with its recorded history.
_Avoid_: Database, archive, store

**Dashboard**:
The observer's landing view: the library as a list, newest first. Opening an experiment from it starts its replay; experiments are renamed there and chosen for a comparison.
_Avoid_: Run picker, home page, experiment dropdown

**Deleting an experiment**:
Permanently removing one experiment and its recorded history from the library. Its analysis output is kept, and no later experiment may take over that output's folder.
_Avoid_: Prune, remove, reset, wipe, archive

**Clearing the library**:
Deleting every experiment in the library at once.
_Avoid_: Prune, reset, wipe, archive

**Background message**:
Benign text that a node sends to one of its linked nodes at random intervals during an experiment. It never changes either node's health.
_Avoid_: Fake message, chatter, noise, ordinary message

### Analysis

**Analysis output**:
The snapshots, graphs and tables produced from one experiment's recorded history.
_Avoid_: Report, results (results are the recorded history itself), plots

**Snapshot**:
The network graph of one experiment as it stood at one moment of its replay.
_Avoid_: Topology image (a topology is the declared setup), screenshot

**Comparison**:
Analysis across two or more chosen experiments that compares how their propagation grew.
_Avoid_: Benchmark, aggregate, batch analysis

**Analysis panel**:
The replay view's area showing an experiment's analysis output.
_Avoid_: Dashboard (that is the landing list)

**Seeded infection**:
A node infected by the observer's start command rather than by another node.
_Avoid_: Patient zero

**Infection gap**:
The time between two consecutive first infections after the seeded infections.
_Avoid_: Interval, delay, latency

**Average infection time**:
The mean infection gap over one experiment.

**Growth model**:
A curve fitted to an experiment's first infections to describe how propagation grew: linear, quadratic, exponential or logistic.
_Avoid_: Trend line, regression

**Best-fitting model**:
The fitted growth model with the highest adjusted R² for one experiment.

**SI reference**:
The no-recovery SI curve built from the average infection time. It is a heuristic, never fitted and never ranked against growth models.
_Avoid_: SI fit, SI model (that is the fitted logistic growth model)
