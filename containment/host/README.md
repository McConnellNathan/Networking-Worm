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

## Host preflight (issue #7)

Requires Linux and Python 3.11+ (`tomllib`). Run from the repository root:

```bash
python3 containment/host/preflight.py
python3 containment/host/preflight.py --config /path/to/vm.toml --min-disk-gb 5
python3 -m unittest discover -s tests -v
```

Preflight checks for `qemu-system-x86_64` on PATH, opens `/dev/kvm` with
read/write access, and queries its API version without creating a VM. It opens
a libvirt management connection and requires that connection to advertise
x86_64 KVM capabilities for the located QEMU executable. There is no software
emulation fallback. Missing dependencies, denied permissions, connection
failures, unavailable acceleration, invalid configuration, and insufficient
resources produce distinct exceptions and a nonzero CLI exit status.

Only local `qemu:///system` (default) and `qemu:///session` URIs are supported:
local RAM, disk, and device checks cannot validate a remote host. A CPU
`hypervisor` flag is reported as `nested_host: detected`; otherwise the result
is `unknown`. Working nested KVM is accepted. Connecting and querying
capabilities checks access to those APIs, but cannot prove every fine-grained
libvirt permission needed by later VM lifecycle operations.

The default configuration is `containment/config/vm.toml`, resolved relative
to the module, independent of the current working directory. It is loaded only
when preflight runs. PR #19 supplies this shared file; preflight does not
create a replacement configuration or import VM provisioning code.

| Setting | Validation/use |
| --- | --- |
| `[vm].name` | Required nonempty project domain name to look up |
| `[vm].memory_mb` | Required positive integer; minimum available RAM in MiB |
| `[vm].disk_size_gb` | Required positive integer; logical disk capacity in GiB |
| `[vm].storage_dir` | Required absolute directory path; filesystem checked for free space |
| `[vm].vcpus`, `[vm].base_image_path` | Validated if present; no vCPU allocation or image inspection |
| `[preflight].min_disk_gb` | Optional positive free-space threshold in GiB |

By default, required free space is **10% of `disk_size_gb`** (3 GiB for a
30 GiB disk), an initial allocation policy for thin-provisioned QCOW2 images.
Set `[preflight].min_disk_gb`, `--min-disk-gb`, or the Python `min_disk_gb`
argument to match the planned workload and reserve. This check does not
reserve disk space or guarantee room for future growth, base-image downloads,
or snapshots. RAM uses `psutil.virtual_memory().available`, or Linux
`MemAvailable` from `/proc/meminfo` if psutil is absent; it never substitutes
total RAM. Increase `min_ram_mb` in Python to include desired host headroom.
If the storage directory is absent, preflight checks its nearest existing
parent without creating directories. Existing files and dangling symlinks in
the storage path are rejected.

Python callers can import `run_preflight` directly:

```python
from containment.host.preflight import run_preflight

result = run_preflight(config_path="containment/config/vm.toml", min_disk_gb=5)
print(result["domain_exists"])  # Boolean; an existing VM is not an error.
```

For tests or callers with already loaded settings, `config={"vm": {...}}`
accepts the same structure without reading a file. Explicit `domain_name`,
`storage_path`, `min_ram_mb`, and `min_disk_gb` parameters override validated
configuration values. Missing or malformed configuration fails clearly.
`PreflightPermissionError` replaces the old custom `PermissionError`;
`DomainConflictError` has been removed because existing domains are allowed.

Checks stop at the first failure. Acquired libvirt connections are closed even
if later checks fail. Tests use `unittest.mock` and temporary directories;
they require neither QEMU, libvirt bindings, nor KVM hardware, and assert that
only inspection methods are called. Preflight never defines, creates,
modifies, starts, or stops a VM.

Preflight validates host capability. It **does not verify network isolation**
or authorize starting an experiment. VM isolation verification remains the
responsibility of issues #10 and #14.
