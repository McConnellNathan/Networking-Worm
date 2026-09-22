```bash
# 1. Install required system dependencies
sudo apt update
sudo apt install -y libvirt-daemon-system libvirt-clients qemu-system-x86 python3-libvirt pkg-config build-essential
pip install libvirt-python

# 2. Enable and start the libvirt service
sudo systemctl enable --now libvirtd

# 3. Grant your user permission to manage VMs without sudo
sudo usermod -aG libvirt,kvm $USER

# 4. Apply group changes to your current shell session (or log out and log back in)
newgrp libvirt
```