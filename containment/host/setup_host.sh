#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_PATH="${SCRIPT_DIR}/../config/vm.toml"

echo "Installing host system dependencies..."
sudo apt update
sudo apt install -y qemu-kvm libvirt-daemon-system libvirt-clients wget guestfs-tools

echo "Adding current user to libvirt and kvm groups..."
sudo usermod -aG libvirt,kvm "$USER"

echo "Ensuring libvirt service is active..."
sudo systemctl enable --now libvirtd

if [ ! -f "$CONFIG_PATH" ]; then
    echo "Error: Configuration file not found at $CONFIG_PATH" >&2
    exit 1
fi

BASE_IMAGE_PATH=$(python3 -c "import tomllib; print(tomllib.load(open('$CONFIG_PATH', 'rb'))['vm']['base_image_path'])")
STORAGE_DIR=$(python3 -c "import tomllib; print(tomllib.load(open('$CONFIG_PATH', 'rb'))['vm']['storage_dir'])")

echo "Ensuring project storage directory exists with correct permissions..."
sudo mkdir -p "$STORAGE_DIR"
sudo chown -R "$USER:libvirt" "$STORAGE_DIR"
sudo chmod 775 "$STORAGE_DIR"

echo "Using base image path from TOML: $BASE_IMAGE_PATH"


if [ ! -f "$BASE_IMAGE_PATH" ]; then
    
    sudo mkdir -p "$(dirname "$BASE_IMAGE_PATH")"

    echo "[+] Downloading Fedora Server 44 QCOW2 Base Image..."
    sudo wget https://download.fedoraproject.org/pub/fedora/linux/releases/44/Server/x86_64/images/Fedora-Server-Guest-Generic-44-1.7.x86_64.qcow2 \
        -O "$BASE_IMAGE_PATH"

    read -sp "Enter root password for Fedora base image: " ROOT_PASS
    echo

    echo "Configuring base image credentials and disabling first-boot setup..."
    sudo virt-customize -a "$BASE_IMAGE_PATH" \
        --root-password "password:$ROOT_PASS" \
        --run-command 'echo "LANG=en_US.UTF-8" > /etc/locale.conf' \
        --run-command 'touch /etc/sysconfig/firstboot' \
        --run-command 'systemctl disable initial-setup.service initial-setup-text.service 2>/dev/null || true' \
        --uninstall cloud-init

    sudo chmod 644 "$BASE_IMAGE_PATH"
else
    echo "Fedora Server base image already exists at $BASE_IMAGE_PATH"
fi

echo "Host setup complete! Log out and back in (or run 'newgrp libvirt') to refresh group permissions."