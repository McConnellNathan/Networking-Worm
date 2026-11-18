# Thin wrapper. All logic lives in the Python scripts.
TOPOLOGY ?= flat
PYTHON ?= python3

.PHONY: experiment replays test test-local

# Run one whole experiment in the isolated VM, then copy the results to the host.
experiment:
	$(PYTHON) containment/run_experiment.py --topology $(TOPOLOGY)

# Replay every past experiment in the observer UI.
replays:
	$(PYTHON) replays.py

# Unit tests. No VM, no containers, no sockets.
test:
	$(PYTHON) -m pytest -q

# Also the loopback tests: real nodes and an observer on 127.0.0.1 only.
test-local:
	$(PYTHON) -m pytest -q --run-local-integration
