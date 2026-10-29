# Package: containers.topologies
# Issue #12: Reproducible Internal Podman Topologies
#
# PURPOSE & PLAN:
# -----------------------------------------------------------------------------
# This package will serve as the Python interface for declarative Podman topology
# management in the CS 585 Network Worm containment environment.
#
# PLANNED EXPORTS:
# -----------------------------------------------------------------------------
# 1. Custom Exceptions:
#    - TopologyError: Base class for topology exceptions.
#    - TopologyConfigError: Raised when topology configuration files are missing or unreadable.
#    - TopologyValidationError: Raised when a topology specification violates schema or security constraints.
#    - TopologyExecutionError: Raised when Podman CLI execution fails during deploy, teardown, or verify.
#
# 2. Configuration & Validation Functions:
#    - load_topology_config(name_or_path): Load and parse topology TOML configuration.
#    - validate_topology_config(name_or_path): Validate schema, IP subnets, and containment invariants.
#
# 3. Lifecycle Functions:
#    - deploy_topology(spec, dry_run=False): Create internal Podman networks and start node containers.
#    - teardown_topology(spec, dry_run=False): Cleanly stop/remove containers and remove networks.
#    - get_topology_status(spec): Inspect running state of networks and containers.
#    - verify_topology_connectivity(spec): Execute probe commands between nodes to verify reachability.
#
# 4. Integration with Issue #13:
#    - This package will be imported directly by the Issue #13 Python orchestration engine
#      (start_network.py / reset_network.py) to manage container topologies inside the guest VM.
