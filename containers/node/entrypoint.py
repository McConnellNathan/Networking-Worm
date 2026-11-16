#!/usr/bin/env python3
"""Node container entrypoint script."""

import os
import sys
from pathlib import Path


def main():
    log_dir = Path(os.environ.get("LOG_DIR", "/var/log/experiment"))
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass

    agent_path = Path("/app/agent/node_agent.py")
    args = sys.argv[1:]

    # If an agent script is installed at /app/agent/node_agent.py, launch it when running default command
    if agent_path.is_file() and (not args or args[0] == "sleep"):
        print(f"Starting agent: {agent_path}", flush=True)
        os.execv(sys.executable, [sys.executable, str(agent_path)] + args)

    # If explicit arguments were provided (e.g. custom diagnostic command), execute them
    if args and args[0] != "sleep":
        os.execvp(args[0], args)

    # Fallback default when no arguments are given or default 'sleep'
    print("Node standby mode active. Idling...", flush=True)
    os.execvp("sleep", ["sleep", "infinity"])


if __name__ == "__main__":
    main()

