#!/usr/bin/env bash
set -euo pipefail

echo "Installing system dependencies (KVM, libvirt, guestfs-tools)..."
sudo apt update
sudo apt install -y qemu-kvm libvirt-daemon-system libvirt-clients bridge-utils wget guestfs-tools

echo "Adding current user to libvirt and kvm groups..."
sudo usermod -aG libvirt,kvm "$USER"

echo "Ensuring libvirt service is active..."
sudo systemctl enable --now libvirtd

echo "Preparing image storage directories..."
IMAGE_DIR="/var/lib/libvirt/images"
PROJECT_VM_DIR="${IMAGE_DIR}/project_vms"
BASE_IMAGE_PATH="${IMAGE_DIR}/Fedora-Server-Guest-Generic-44-1.7.x86_64.qcow2"

sudo mkdir -p "$PROJECT_VM_DIR"

sudo chown -R root:libvirt "$PROJECT_VM_DIR"
sudo chmod 775 "$PROJECT_VM_DIR"

if [ ! -f "$BASE_IMAGE_PATH" ]; then
    echo "Downloading Fedora Server 44 QCOW2 Base Image..."
    sudo wget https://download.fedoraproject.org/pub/fedora/linux/releases/44/Server/x86_64/images/Fedora-Server-Guest-Generic-44-1.7.x86_64.qcow2 \
        -O "$BASE_IMAGE_PATH"

    echo "Setting default root password ('fedora') on base image..."
    sudo virt-customize -a "$BASE_IMAGE_PATH" \
        --root-password password:fedora \
        --uninstall cloud-init

    sudo chmod 644 "$BASE_IMAGE_PATH"
else
    echo "Fedora Server base image already exists at $BASE_IMAGE_PATH"
fi

echo "Configuring base image credentials and disabling first-boot setup..."
    sudo virt-customize -a "$BASE_IMAGE_PATH" \
        --root-password password:fedora \
        --run-command 'echo "LANG=en_US.UTF-8" > /etc/locale.conf' \
        --run-command 'touch /etc/sysconfig/firstboot' \
        --run-command 'systemctl disable initial-setup.service initial-setup-text.service 2>/dev/null || true' \
        --uninstall cloud-init

echo "Setup complete! Please log out and back in (or run 'newgrp libvirt') to apply group permissions."