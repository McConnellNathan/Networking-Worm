#!/usr/bin/env bash
set -euo pipefail

# Provision Fedora Server guest for CS 585 Networking-Worm experiment environment.
# Installs Python 3, Podman, networking tools, guest controls, and optionally caches images.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MODE="provisioning"
IMAGES_TO_CACHE=()
ARCHIVES_TO_LOAD=()

while [[ $# -gt 0 ]]; do
    case "$1" in
        --mode)
            MODE="$2"
            shift 2
            ;;
        --cache-image)
            IMAGES_TO_CACHE+=("$2")
            shift 2
            ;;
        --load-image)
            ARCHIVES_TO_LOAD+=("$2")
            shift 2
            ;;
        *)
            MODE="$1"
            shift
            ;;
    esac
done

echo "Configuring Fedora Server guest environment..."

# 1. Install required packages
if command -v dnf >/dev/null 2>&1; then
    dnf install -y python3 podman iproute iputils tcpdump
elif command -v apt-get >/dev/null 2>&1; then
    apt-get update && apt-get install -y python3 podman iproute2 iputils-ping tcpdump
fi

# Configure sysctl and Podman defaults for unprivileged ICMP ping
if [[ -d /etc/sysctl.d ]]; then
    echo "net.ipv4.ping_group_range = 0 2147483647" > /etc/sysctl.d/99-containment-ping.conf
    sysctl -w net.ipv4.ping_group_range="0 2147483647" 2>/dev/null || true
fi
mkdir -p /etc/containers/containers.conf.d
cat <<'EOF' > /etc/containers/containers.conf.d/99-ping.conf
[containers]
default_sysctls = [
  "net.ipv4.ping_group_range=0 65534",
]
EOF

# 2. Set up /etc/containment directory and initial mode
mkdir -p /etc/containment
echo "$MODE" > /etc/containment/mode
chmod 0644 /etc/containment/mode

# 3. Install guest control script and create convenient symlink
if [[ -f "${SCRIPT_DIR}/guest_control.py" ]]; then
    install -m 0755 "${SCRIPT_DIR}/guest_control.py" /usr/local/bin/guest-control
elif [[ -f /usr/local/bin/guest_control.py ]]; then
    ln -sf /usr/local/bin/guest_control.py /usr/local/bin/guest-control
fi
if [[ -f /usr/local/bin/guest-control ]]; then
    ln -sf /usr/local/bin/guest-control /usr/local/bin/containment-guest-control
fi

# 4. Install systemd service
if [[ -f "${SCRIPT_DIR}/containment-experiment.service" ]]; then
    install -m 0644 "${SCRIPT_DIR}/containment-experiment.service" /etc/systemd/system/containment-experiment.service
    systemctl daemon-reload
    systemctl disable containment-experiment.service 2>/dev/null || true
fi

# 5. Set up dedicated unprivileged experiment user for rootless Podman
if ! id -u experiment >/dev/null 2>&1; then
    echo "Creating dedicated non-root 'experiment' user (UID 1001)..."
    useradd -m -s /bin/bash -u 1001 experiment
fi

# Ensure subuid and subgid allocations exist for rootless Podman
if ! grep -q "^experiment:" /etc/subuid 2>/dev/null; then
    echo "experiment:100000:65536" >> /etc/subuid
fi
if ! grep -q "^experiment:" /etc/subgid 2>/dev/null; then
    echo "experiment:100000:65536" >> /etc/subgid
fi

# Enable systemd linger so rootless user services & containers remain active
if command -v loginctl >/dev/null 2>&1; then
    loginctl enable-linger experiment 2>/dev/null || true
fi

# 6. Locate and build experiment container images for 'experiment' user
CONTAINERS_SRC=""
for candidate in "/root/containers" "/opt/containers" "${SCRIPT_DIR}/../../containers" "${SCRIPT_DIR}/../containers"; do
    if [[ -d "$candidate" && -f "${candidate}/node/Containerfile" ]]; then
        CONTAINERS_SRC="$candidate"
        break
    fi
done

if [[ -n "$CONTAINERS_SRC" ]]; then
    echo "Setting up container sources for 'experiment' user..."
    mkdir -p /home/experiment/containers
    cp -r "${CONTAINERS_SRC}"/* /home/experiment/containers/
    chown -R experiment:experiment /home/experiment/containers

    if command -v podman >/dev/null 2>&1; then
        echo "Building experiment-node container image as 'experiment' user..."
        su - experiment -c "podman build -t experiment-node:0.1.0 -t experiment-node:latest /home/experiment/containers/node"
        if [[ -f /home/experiment/containers/topologies/segmented/router/Containerfile ]]; then
            echo "Building boundary-router container image as 'experiment' user..."
            su - experiment -c "podman build -t boundary-router:0.1.0 -t boundary-router:latest /home/experiment/containers/topologies/segmented/router"
        fi
    fi
fi

# 7. Cache container images if requested
for img in "${IMAGES_TO_CACHE[@]}"; do
    echo "Caching container image: $img"
    if id -u experiment >/dev/null 2>&1; then
        su - experiment -c "podman pull '$img'" || podman pull "$img"
    else
        podman pull "$img"
    fi
done

for archive in "${ARCHIVES_TO_LOAD[@]}"; do
    echo "Loading container image archive: $archive"
    if id -u experiment >/dev/null 2>&1; then
        su - experiment -c "podman load -i '$archive'" || podman load -i "$archive"
    else
        podman load -i "$archive"
    fi
done

echo "Fedora Server guest provisioning complete. Current mode: $(/usr/local/bin/guest-control get-mode)"
