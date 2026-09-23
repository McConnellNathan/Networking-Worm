# Containment VM Infrastructure

This module provisions and manages the headless Fedora Server project VM using Python and `libvirt` (backed by KVM/QEMU).

## Host Setup (One-Time Only)

Run the host setup script **once** to install system dependencies (KVM/libvirt), configure storage permissions, and download/prepare the base Fedora Server image. Subsequent VM creations reuse this initial setup and do not require re-running this script.

```bash
chmod +x containment/host/setup_host.sh
./containment/host/setup_host.sh
```

Note: If this is your first time setting up libvirt, refresh your shell group membership or log out and back in:
```bash
newgrp libvirt
```

## Python Environment Setup
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt #TODO make a project wide requirments
```

## Managing the VM

All VM settings (RAM, CPUs, disk size) are configured in containment/config/vm.toml

### Create and Define VM
Creates the copy-on-write qcow2 overlay disk and defines the domain in libvirt

```bash
python containment/host/vm.py
```
### Start the VM

```bash
python containment/host/vm.py start
```

### Confirm it is running
There are a variety of commands to use to check if it is running or not running
```bash
virsh list
virsh list --all 
virsh -c qemu:///system list --all
```

### Stop the VM
```bash
python containment/host/vm.py stop
```

## Helpful Commands

```bash
# Recommended: Set default URI so you don't need -c qemu:///system every time
export LIBVIRT_DEFAULT_URI="qemu:///system"
```


### Clean your VM
You might need this if you do something bad.
```bash
virsh -c qemu:///system destroy fedora-server
virsh -c qemu:///system undefine fedora-server
rm -f /var/lib/libvirt/images/project_vms/fedora-server.qcow2
```

### Acess the console
```bash
virsh -c qemu:///system console fedora-server
# Default login: root / Password: fedora
# Press Ctrl + ] to exit console
```



