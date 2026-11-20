# Thin wrapper. All logic lives in the Python scripts.
# TOPOLOGY: a folder name under containers/topologies/ or a path to a topology
# TOML. Leave it unset and `make experiment` asks you to pick one, or to create
# a new one with the topology wizard (python3 -m containers.topologies.wizard).
PYTHON ?= python3

# Run recipes in bash on every distro (Ubuntu's /bin/sh is dash, Fedora's is bash).
SHELL := /bin/bash

# Runs a command with the libvirt/kvm groups active, even right after setup
# added them (no log out needed). A no-op when the groups are already active.
WITH_GROUPS = bash containment/host/with_host_groups.sh

# Pinned Fedora base image, as documented in containment/README.md. Verify the
# digest against Fedora's signed CHECKSUM file before overriding either value.
IMAGE_URL ?= https://dl.fedoraproject.org/pub/fedora/linux/releases/44/Server/x86_64/images/Fedora-Server-Guest-Generic-44-1.7.x86_64.qcow2
IMAGE_SHA256 ?= 446c01f71e3c6cd3889af66fec927b8d1160b8e0744243d7861c2b8b2ddd3f0e

# 1 = `make experiment` runs whatever is missing first: `make setup` when the
#     host is not ready, then `make provision` when the VM's gold snapshot is
#     missing or out of date.
# 0 = it stops with instructions instead. Setup uses sudo and changes host config.
AUTO_SETUP ?= 1

.PHONY: experiment replays clear-experiments test test-local setup check-host ensure-host provision ensure-provisioned clean uninstall

# Host is ready when preflight passes and the verified base image and its
# checksum receipt exist (paths come from containment/config/vm.toml).
IMAGE_PRESENT = $(PYTHON) -c 'import pathlib, sys, tomllib; \
vm = tomllib.load(open("containment/config/vm.toml", "rb"))["vm"]; \
image = pathlib.Path(vm["base_image_path"]); \
receipt = pathlib.Path(str(image) + ".sha256"); \
sys.exit(0 if image.is_file() and receipt.is_file() else 1)'
HOST_READY = $(WITH_GROUPS) $(PYTHON) containment/host/preflight.py >/dev/null 2>&1 && $(IMAGE_PRESENT)

# One-time host setup: packages, libvirt, storage permissions, verified base image.
# Uses sudo and prompts for the guest root password. Safe to rerun.
SETUP_CMD = $(PYTHON) containment/host/setup_host.py --image-url '$(IMAGE_URL)' --sha256 '$(IMAGE_SHA256)'

setup:
	$(SETUP_CMD)

# Report whether the host is set up. Read-only; exits non-zero when it is not.
check-host:
	@$(WITH_GROUPS) $(PYTHON) containment/host/preflight.py
	@$(IMAGE_PRESENT) || { echo "[HOST NOT READY] Verified base image or checksum receipt is missing."; exit 1; }
	@echo "[HOST READY]"

# Run setup first only if the host is not ready. Fails closed if still not ready.
ensure-host:
	@if $(HOST_READY); then \
		:; \
	elif [ "$(AUTO_SETUP)" = "1" ]; then \
		echo "Host is not set up; running 'make setup' (uses sudo)."; \
		$(SETUP_CMD) || exit 1; \
		$(HOST_READY) || { \
			echo "Setup finished but the host is still not ready. Run 'make check-host' to see why."; \
			exit 1; }; \
	else \
		echo "Host is not set up. Run 'make setup' (AUTO_SETUP=0 disables automatic setup)."; \
		exit 1; \
	fi

# Provision the VM disk (Podman, experiment user, container images, messaging
# code) and save the gold snapshot every experiment starts from. A fingerprint of
# the baked-in files is saved with it, so `make experiment` re-provisions on its
# own after node.py, protocol/, containers/, containment/guest/ etc. change.
PROVISION_CMD = $(WITH_GROUPS) $(PYTHON) containment/provision_vm.py

provision: ensure-host
	$(PROVISION_CMD)

# Provision first only if the gold snapshot is missing or stale. Fails closed if
# it still is afterwards. `--check` names what changed in a stale snapshot.
ensure-provisioned: ensure-host
	@if state="$$($(PYTHON) containment/provision_vm.py --check)"; then \
		:; \
	elif [ "$(AUTO_SETUP)" = "1" ]; then \
		echo "$$state"; \
		echo "VM is not provisioned or out of date; running 'make provision'."; \
		$(PROVISION_CMD) --if-needed || exit 1; \
		$(PYTHON) containment/provision_vm.py --check; \
	else \
		echo "$$state"; \
		echo "VM is not provisioned or out of date. Run 'make provision' (AUTO_SETUP=0 disables automatic provisioning)."; \
		exit 1; \
	fi

# Run one whole experiment in the isolated VM, then copy the results to the host.
# On a new machine this first sets up the host and provisions the VM.
experiment: ensure-provisioned
	$(WITH_GROUPS) $(PYTHON) containment/run_experiment.py $(if $(TOPOLOGY),--topology '$(TOPOLOGY)')
	@echo "Next: run 'make replays' to watch it in the observer."

# Undo setup. Both list what they remove and ask first (YES=1 skips the prompt).
# clean:     VM domain, VM disks and gold snapshot, base image, host Podman images.
#            The next `make experiment` sets up and provisions from scratch.
# uninstall: clean, then libvirt units, libvirt/kvm group membership, kernel hook
#            and virtualization packages (podman and curl are kept).
# Neither touches ./experiments. Refuses while results are still on the VM disk
# (FORCE=1 discards them).
TEARDOWN_FLAGS = $(if $(filter 1,$(YES)),--yes) $(if $(filter 1,$(FORCE)),--force)

clean:
	$(PYTHON) containment/host/teardown_host.py $(TEARDOWN_FLAGS)

uninstall:
	$(PYTHON) containment/host/teardown_host.py --uninstall $(TEARDOWN_FLAGS)

# Replay every past experiment in the observer UI. Delete one there with Delete.
replays:
	$(PYTHON) replay.py

# Clear the library: delete every experiment's recorded history and raw copies
# (./experiments/library.sqlite and ./experiments/runs/). Lists them and asks
# first (YES=1 skips the prompt). Keeps ./output/, the VM and any experiment still
# waiting on the VM disk. Refuses while a replay is open (close it with Exit).
clear-experiments:
	$(PYTHON) containment/host/clear_experiments.py $(if $(filter 1,$(YES)),--yes)

# Unit tests. No VM, no containers, no sockets.
test:
	$(PYTHON) -m pytest -q

# Also the loopback tests: real nodes and an observer on 127.0.0.1 only.
test-local:
	$(PYTHON) -m pytest -q --run-local-integration
