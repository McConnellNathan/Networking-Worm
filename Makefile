# Thin wrapper. All logic lives in the Python scripts.
TOPOLOGY ?= flat
PYTHON ?= python3

# Pinned Fedora base image, as documented in containment/README.md. Verify the
# digest against Fedora's signed CHECKSUM file before overriding either value.
IMAGE_URL ?= https://dl.fedoraproject.org/pub/fedora/linux/releases/44/Server/x86_64/images/Fedora-Server-Guest-Generic-44-1.7.x86_64.qcow2
IMAGE_SHA256 ?= 446c01f71e3c6cd3889af66fec927b8d1160b8e0744243d7861c2b8b2ddd3f0e

# 1 = `make experiment` runs `make setup` first when the host is not ready.
# 0 = it stops with instructions instead. Setup uses sudo and changes host config.
AUTO_SETUP ?= 1

.PHONY: experiment replays test test-local setup check-host ensure-host

# Host is ready when preflight passes and the verified base image and its
# checksum receipt exist (paths come from containment/config/vm.toml).
IMAGE_PRESENT = $(PYTHON) -c 'import pathlib, sys, tomllib; \
vm = tomllib.load(open("containment/config/vm.toml", "rb"))["vm"]; \
image = pathlib.Path(vm["base_image_path"]); \
receipt = pathlib.Path(str(image) + ".sha256"); \
sys.exit(0 if image.is_file() and receipt.is_file() else 1)'
HOST_READY = $(PYTHON) containment/host/preflight.py >/dev/null 2>&1 && $(IMAGE_PRESENT)

# One-time host setup: packages, libvirt, storage permissions, verified base image.
# Uses sudo and prompts for the guest root password. Safe to rerun.
SETUP_CMD = $(PYTHON) containment/host/setup_host.py --image-url '$(IMAGE_URL)' --sha256 '$(IMAGE_SHA256)'

setup:
	$(SETUP_CMD)

# Report whether the host is set up. Read-only; exits non-zero when it is not.
check-host:
	@$(PYTHON) containment/host/preflight.py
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
			echo "Setup finished but the host is still not ready."; \
			echo "If it just added you to the libvirt/kvm groups, log out and back in, then run 'make check-host'."; \
			exit 1; }; \
	else \
		echo "Host is not set up. Run 'make setup' (AUTO_SETUP=0 disables automatic setup)."; \
		exit 1; \
	fi

# Run one whole experiment in the isolated VM, then copy the results to the host.
experiment: ensure-host
	$(PYTHON) containment/run_experiment.py --topology $(TOPOLOGY)

# Replay every past experiment in the observer UI.
replays:
	$(PYTHON) replay.py

# Unit tests. No VM, no containers, no sockets.
test:
	$(PYTHON) -m pytest -q

# Also the loopback tests: real nodes and an observer on 127.0.0.1 only.
test-local:
	$(PYTHON) -m pytest -q --run-local-integration
