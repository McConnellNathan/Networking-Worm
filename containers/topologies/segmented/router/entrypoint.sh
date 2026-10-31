#!/bin/sh
set -eu

# CS 585 Segmented Boundary Router & Firewall Entrypoint
# Manages IPv4 packet forwarding and packet filtering between Subnet A and Subnet B.

FIREWALL_MODE="${FIREWALL_MODE:-filter}"
ALLOWED_PORTS="${ALLOWED_PORTS:-8080,5000}"
LOG_FILE="/var/log/experiment/router.log"

mkdir -p /var/log/experiment 2>/dev/null || true

log_msg() {
    msg="[$(date -u +'%Y-%m-%dT%H:%M:%SZ')] [router] $1"
    echo "$msg"
    echo "$msg" >> "$LOG_FILE" 2>/dev/null || true
}

log_msg "Initializing boundary router (mode: $FIREWALL_MODE)..."

# 1. Verify IPv4 packet forwarding within the container network namespace
if [ -r /proc/sys/net/ipv4/ip_forward ]; then
    val=$(cat /proc/sys/net/ipv4/ip_forward 2>/dev/null || echo "0")
    if [ "$val" = "1" ]; then
        log_msg "IPv4 packet forwarding is enabled (net.ipv4.ip_forward=1)"
    else
        log_msg "Attempting to enable IPv4 packet forwarding..."
        echo 1 > /proc/sys/net/ipv4/ip_forward 2>/dev/null || log_msg "Note: /proc/sys is read-only; configure via --sysctl net.ipv4.ip_forward=1"
    fi
fi

# 2. Configure packet filtering policies based on FIREWALL_MODE
case "$FIREWALL_MODE" in
    drop)
        log_msg "Configuring policy 'drop': Total cross-subnet isolation."
        iptables -F FORWARD 2>/dev/null || true
        iptables -P FORWARD DROP 2>/dev/null || true
        ;;

    filter)
        log_msg "Configuring policy 'filter': Permitting established connections, ICMP, and ports: $ALLOWED_PORTS"
        iptables -F FORWARD 2>/dev/null || true
        iptables -P FORWARD DROP 2>/dev/null || true
        # Allow established / related traffic
        iptables -A FORWARD -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT 2>/dev/null || true
        # Allow ICMP ping for reachability diagnostics
        iptables -A FORWARD -p icmp -j ACCEPT 2>/dev/null || true
        # Allow designated service ports
        OLD_IFS="$IFS"
        IFS=','
        for port in $ALLOWED_PORTS; do
            p=$(echo "$port" | tr -d ' ')
            if [ -n "$p" ]; then
                iptables -A FORWARD -p tcp --dport "$p" -j ACCEPT 2>/dev/null || true
                iptables -A FORWARD -p udp --dport "$p" -j ACCEPT 2>/dev/null || true
            fi
        done
        IFS="$OLD_IFS"
        ;;

    allow)
        log_msg "Configuring policy 'allow': Unrestricted cross-subnet routing."
        iptables -F FORWARD 2>/dev/null || true
        iptables -P FORWARD ACCEPT 2>/dev/null || true
        ;;

    *)
        log_msg "Unknown FIREWALL_MODE '$FIREWALL_MODE'; failing closed to 'drop'."
        iptables -F FORWARD 2>/dev/null || true
        iptables -P FORWARD DROP 2>/dev/null || true
        ;;
esac

log_msg "Boundary router active and forwarding."

# 3. Handle termination signals gracefully
cleanup() {
    log_msg "Received shutdown signal. Stopping router..."
    exit 0
}
trap cleanup TERM INT

# 4. Stand by in foreground
exec sleep infinity
