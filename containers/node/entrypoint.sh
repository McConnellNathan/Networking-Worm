#!/bin/sh
set -e

# CS 585 Experiment Node Entrypoint
# Initializes the isolated node environment and runs the propagation agent or fallback command.

LOG_DIR="${LOG_DIR:-/var/log/experiment}"
if [ ! -d "$LOG_DIR" ]; then
    mkdir -p "$LOG_DIR" 2>/dev/null || true
fi

# If an agent script is installed at /app/agent/node_agent.py, launch it when running default command
if [ -f /app/agent/node_agent.py ] && { [ "$#" -eq 0 ] || [ "$1" = "sleep" ]; }; then
    echo "[experiment-node] Starting agent: /app/agent/node_agent.py"
    exec python3 /app/agent/node_agent.py "$@"
fi

# If arguments were provided (e.g., custom diagnostic command or shell), execute them
if [ "$#" -gt 0 ]; then
    exec "$@"
fi

# Fallback default when no arguments are given
echo "[experiment-node] Node standby mode active. Idling..."
exec sleep infinity

