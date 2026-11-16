#!/usr/bin/env python3
"""Router and firewall container entrypoint script."""

import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

LOG_FILE = Path("/var/log/experiment/router.log")


def log_msg(msg):
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    line = f"[{now}] {msg}"
    print(line, flush=True)
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def run_iptables(args):
    cmd = ["iptables"] + args
    try:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        return True
    except FileNotFoundError:
        return False


def setup_ip_forwarding():
    proc_path = Path("/proc/sys/net/ipv4/ip_forward")
    if proc_path.exists():
        try:
            val = proc_path.read_text(encoding="utf-8").strip()
            if val == "1":
                log_msg("IPv4 packet forwarding is enabled (net.ipv4.ip_forward=1)")
                return
        except OSError:
            pass

        log_msg("Attempting to enable IPv4 packet forwarding...")
        try:
            proc_path.write_text("1\n", encoding="utf-8")
        except OSError:
            log_msg("Note: /proc/sys is read-only; configure via --sysctl net.ipv4.ip_forward=1")


def configure_firewall(firewall_mode, allowed_ports_raw):
    mode = firewall_mode.lower().strip()
    if mode == "drop":
        log_msg("Configuring policy 'drop': Total cross-subnet isolation.")
        run_iptables(["-F", "FORWARD"])
        run_iptables(["-P", "FORWARD", "DROP"])

    elif mode == "filter":
        log_msg(f"Configuring policy 'filter': Permitting established connections, ICMP, and ports: {allowed_ports_raw}")
        run_iptables(["-F", "FORWARD"])
        run_iptables(["-P", "FORWARD", "DROP"])
        # Allow established / related traffic
        run_iptables(["-A", "FORWARD", "-m", "conntrack", "--ctstate", "ESTABLISHED,RELATED", "-j", "ACCEPT"])
        # Allow ICMP ping for reachability diagnostics
        run_iptables(["-A", "FORWARD", "-p", "icmp", "-j", "ACCEPT"])
        # Allow designated service ports
        for port in allowed_ports_raw.split(","):
            port_clean = port.strip()
            if port_clean.isdigit():
                run_iptables(["-A", "FORWARD", "-p", "tcp", "--dport", port_clean, "-j", "ACCEPT"])
                run_iptables(["-A", "FORWARD", "-p", "udp", "--dport", port_clean, "-j", "ACCEPT"])

    elif mode == "diode":
        log_msg("Configuring policy 'diode': Unidirectional data diode (Subnet A -> Subnet B only).")
        run_iptables(["-F", "FORWARD"])
        run_iptables(["-P", "FORWARD", "DROP"])
        # Allow established / related return traffic
        run_iptables(["-A", "FORWARD", "-m", "conntrack", "--ctstate", "ESTABLISHED,RELATED", "-j", "ACCEPT"])
        # Allow new connections originating from primary interface (eth0)
        run_iptables(["-A", "FORWARD", "-i", "eth0", "-m", "conntrack", "--ctstate", "NEW", "-j", "ACCEPT"])
        # Allow ICMP ping initiated from primary interface (eth0)
        run_iptables(["-A", "FORWARD", "-i", "eth0", "-p", "icmp", "-j", "ACCEPT"])

    elif mode == "allow":
        log_msg("Configuring policy 'allow': Unrestricted cross-subnet routing.")
        run_iptables(["-F", "FORWARD"])
        run_iptables(["-P", "FORWARD", "ACCEPT"])

    else:
        log_msg(f"Unknown FIREWALL_MODE '{firewall_mode}'; failing closed to 'drop'.")
        run_iptables(["-F", "FORWARD"])
        run_iptables(["-P", "FORWARD", "DROP"])


def main():
    firewall_mode = os.environ.get("FIREWALL_MODE", "filter")
    allowed_ports = os.environ.get("ALLOWED_PORTS", "8080,5000")

    log_msg(f"Initializing boundary router (mode: {firewall_mode})...")

    # 1. Verify IPv4 packet forwarding
    setup_ip_forwarding()

    # 2. Configure packet filtering policies
    configure_firewall(firewall_mode, allowed_ports)

    log_msg("Boundary router active and forwarding.")

    # 3. Stand by in foreground
    os.execvp("sleep", ["sleep", "infinity"])


if __name__ == "__main__":
    main()

