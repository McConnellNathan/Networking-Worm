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

# 2. Set up /etc/containment directory and initial mode
mkdir -p /etc/containment
echo "$MODE" > /etc/containment/mode
chmod 0644 /etc/containment/mode

# 3. Install guest control script and create convenient symlink
install -m 0755 "${SCRIPT_DIR}/guest_control.py" /usr/local/bin/guest-control
ln -sf /usr/local/bin/guest-control /usr/local/bin/containment-guest-control

# 4. Install systemd service
if [[ -f "${SCRIPT_DIR}/containment-experiment.service" ]]; then
    install -m 0644 "${SCRIPT_DIR}/containment-experiment.service" /etc/systemd/system/containment-experiment.service
    systemctl daemon-reload
    systemctl disable containment-experiment.service 2>/dev/null || true
fi

# 5. Cache container images if requested
for img in "${IMAGES_TO_CACHE[@]}"; do
    echo "Caching container image: $img"
    podman pull "$img"
done

for archive in "${ARCHIVES_TO_LOAD[@]}"; do
    echo "Loading container image archive: $archive"
    podman load -i "$archive"
done

echo "Fedora Server guest provisioning complete. Current mode: $(/usr/local/bin/guest-control get-mode)"
