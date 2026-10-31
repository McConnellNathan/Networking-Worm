# Containment Architecture

This directory documents the proposed containment architecture for the CS 585 Networking-Worm project.

The goal is to run a **benign propagation experiment** in a small, reproducible network while ensuring experimental traffic cannot reach the physical CS host's LAN or the Internet.

Implementation work is tracked by the containment epic: #6.

## Host setup and VM quick start

This section is the practical path for preparing a Linux host, creating the
Fedora Server experiment VM, and starting/stopping it safely. The commands below
are intended to be run from the repository root.

The current implementation supports **Fedora**, **Ubuntu**, and **Debian-family**
Linux hosts using KVM/QEMU and system libvirt. The host distribution does not
need to match the Fedora Server guest.

> **Safety:** Creating and starting the outer Fedora VM is not the same as
> authorizing a propagation experiment. Do not run the benign propagation
> workload until the later isolation checks from issues #10 and #14 pass.

### 1. Run the unit tests

The unit tests mock privileged host operations, libvirt, and QEMU where
appropriate, so they can be run before provisioning the real VM:

```bash
python3 -m unittest discover -s tests -v
bash -n containment/host/setup_host.sh
```

Do not treat unit-test success as proof that the host can actually launch the
VM. A real `qemu:///system` start test is still required on each host class.

### 2. Check the VM configuration

The VM is configured in:

```text
containment/config/vm.toml
```

The current configuration uses a headless Fedora Server guest with:

```text
name:        fedora-server
memory:      4096 MiB
vCPUs:       2
disk:        30 GiB virtual QCOW2 overlay
storage:     /var/lib/libvirt/images/project_vms
libvirt URI: qemu:///system
```

Review the configuration before provisioning a new lab machine:

```bash
cat containment/config/vm.toml
```

### 3. Obtain and verify the Fedora Server image

Use the official Fedora Server x86_64 QCOW2 image and independently verify its
published checksum/signature before giving the digest to the setup script.

The host setup script deliberately requires both:

- an HTTPS image URL; and
- a verified 64-character SHA256 digest.

For the Fedora 44 image used during development and real-host validation, the
command was:

```bash
bash containment/host/setup_host.sh \
  --image-url 'https://dl.fedoraproject.org/pub/fedora/linux/releases/44/Server/x86_64/images/Fedora-Server-Guest-Generic-44-1.7.x86_64.qcow2' \
  --sha256 '446c01f71e3c6cd3889af66fec927b8d1160b8e0744243d7861c2b8b2ddd3f0e'
```

Before using that example on a new machine, confirm that the intended Fedora
image and checksum are still the ones the project wants to use. Do not trust a
digest copied from an unauthenticated download.

### 4. What the host setup script does

`containment/host/setup_host.sh` performs the host-side provisioning needed by
the VM manager.

On Ubuntu/Debian it installs the appropriate QEMU/libvirt packages with
`apt`. On Fedora it installs them with `dnf` and enables the modular libvirt
sockets.

The setup script also:

- adds the invoking user to the `libvirt` and `kvm` groups;
- prepares `/var/lib/libvirt/images/project_vms`;
- configures the project storage directory as owner/group managed with mode
  `2771`, allowing the libvirt QEMU runtime to traverse it without granting
  world listing or write permission;
- restores the normal SELinux context with `restorecon` when available;
- downloads the Fedora base image into a private temporary directory;
- verifies the supplied SHA256 before customization;
- runs `virt-customize --no-network` as the invoking user;
- prompts for the Fedora guest's root password without placing it on the command
  line or in the environment;
- publishes the customized base image without overwriting an existing image;
- stores a post-customization SHA256 receipt used by the VM manager.

If a valid customized base image and matching receipt already exist, rerunning
the setup script does **not** redownload or replace the image. It repairs the
project storage permissions/context and prints:

```text
Verified existing base image; no image changes made.
```

After the first setup on a new host, log out and back in if needed so new
`libvirt`/`kvm` group membership takes effect.

### 5. Run the host preflight

The preflight is the first real host validation step. Run it after
`setup_host.sh` and before creating or starting the VM:

```bash
python3 containment/host/preflight.py
```

It is inspection-only: preflight does **not** create disks, define a domain,
start a VM, modify networking, or change host configuration.

By default it reads:

```text
containment/config/vm.toml
```

You can use another configuration file when needed:

```bash
python3 containment/host/preflight.py --config /path/to/vm.toml
```

You can also override the minimum free-space requirement:

```bash
python3 containment/host/preflight.py --min-disk-gb 5
```

#### What preflight checks

Preflight fails at the first failed requirement and returns a nonzero exit
status. It checks:

1. **Configuration**
   - the VM name is present and valid;
   - memory and disk sizes are positive;
   - `storage_dir` is an absolute path;
   - optional values such as vCPUs and the base-image path are valid when
     present.

2. **QEMU availability**
   - `qemu-system-x86_64` exists on `PATH`;
   - the VM will use hardware-assisted KVM rather than silently falling back to
     software emulation.

3. **KVM access**
   - `/dev/kvm` exists;
   - the invoking user can open it for read/write access;
   - the KVM API responds successfully.

4. **Libvirt access**
   - a local libvirt connection can be opened;
   - the default connection is `qemu:///system`;
   - libvirt reports x86_64 KVM support for the QEMU executable being used.

5. **Available memory**
   - the host has at least the configured amount of currently available RAM;
   - the check uses available memory rather than total installed memory.

6. **Available disk space**
   - the configured storage filesystem has enough free space for the project's
     thin-provisioned QCOW2 policy;
   - by default the threshold is 10% of `disk_size_gb`, so the current 30 GiB
     configuration requires at least 3 GiB free;
   - `--min-disk-gb` or `[preflight].min_disk_gb` can raise this threshold.

7. **Storage path sanity**
   - the configured storage path is suitable for the local host check;
   - if the final directory does not yet exist, preflight checks the nearest
     existing parent;
   - conflicting files or dangling symlinks in the storage path are rejected.

8. **Existing domain status**
   - preflight checks whether the configured VM name already exists in libvirt;
   - an existing domain is reported as `domain_exists: true`, not treated as
     an error.

9. **Nested virtualization indicator**
   - when the CPU exposes the `hypervisor` flag, preflight reports
     `nested_host: detected`;
   - otherwise it reports `unknown`;
   - this is informational and does not replace the actual KVM checks above.

A successful run prints a result similar to:

```text
status: success
uri: qemu:///system
domain_name: fedora-server
domain_exists: false
kvm_available: true
nested_host: unknown
storage_path: /var/lib/libvirt/images/project_vms
memory_mb: 4096
disk_size_gb: 30
min_disk_gb: 3.0
```

The exact `domain_exists` and `nested_host` values may differ by machine.

If preflight fails, fix that host requirement before proceeding to
`vm create` or `vm start`. Do not bypass a KVM, libvirt, memory, or storage
failure just to get the VM running.

Useful manual checks after preflight are:

```bash
virsh -c qemu:///system list --all
ls -ld /var/lib/libvirt/images/project_vms
```

The project storage directory should normally look like:

```text
drwxrws--x ... <user> libvirt ... /var/lib/libvirt/images/project_vms
```

On SELinux hosts, verify the storage context if troubleshooting:

```bash
ls -ldZ /var/lib/libvirt/images/project_vms
ls -lZ /var/lib/libvirt/images/project_vms/
```

The project storage and VM images should use the normal libvirt image context,
typically `virt_image_t` on Fedora.

### 6. Create the Fedora Server VM

Create or reuse the configured VM:

```bash
python3 -m containment.host.vm create
```

Creation is idempotent. If a matching domain and valid overlay already exist,
the manager validates and reuses them instead of creating duplicates.

Inspect the result:

```bash
virsh -c qemu:///system list --all
```

Before startup, the expected state is similar to:

```text
 Id   Name            State
-------------------------------
 -    fedora-server   shut off
```

The overlay lives at:

```text
/var/lib/libvirt/images/project_vms/fedora-server.qcow2
```

The overlay is copy-on-write, so its physical file size can initially be much
smaller than the configured 30 GiB virtual capacity.

### 7. Start the VM

Run:

```bash
python3 -m containment.host.vm start
```

Then verify:

```bash
virsh -c qemu:///system list --all
```

Expected state:

```text
 Id   Name            State
-------------------------------
 1    fedora-server   running
```

The numeric ID may differ.

The VM definition is intentionally headless and should have **no external
network interface** attached. Verify this after startup:

```bash
virsh -c qemu:///system dumpxml fedora-server | grep '<interface'
```

No output is the expected result. `grep` returning status 1 in this case means
it found no `<interface>` element, which is desirable for the current
experiment-mode VM definition.

For a more complete inspection:

```bash
virsh -c qemu:///system dumpxml fedora-server
```

Do not manually add NAT, bridge, macvtap/direct, or other external interfaces
to the experiment VM.

### 8. Open the Fedora serial console

Connect with:

```bash
virsh -c qemu:///system console fedora-server
```

If the screen initially appears blank, press **Enter** to display the login
prompt.

Log in as:

```text
root
```

using the guest root password selected during `setup_host.sh`.

Exit the serial console with:

```text
Ctrl + ]
```

The host controls the experiment VM through libvirt; an external guest NIC or
host-to-guest SSH connection is not required for normal VM lifecycle control.

### 9. Stop the VM

Request a normal shutdown:

```bash
python3 -m containment.host.vm stop
```

Then check:

```bash
virsh -c qemu:///system list --all
```

The final state should be:

```text
fedora-server   shut off
```

If an emergency hard stop is required:

```bash
python3 -m containment.host.vm force-stop
```

`force-stop` destroys the running VM process and may lose unflushed guest
data. Prefer the normal `stop` command.

### 10. Normal lifecycle commands

Once a host is provisioned, the common workflow is:

```bash
# Validate the host.
python3 containment/host/preflight.py

# Create/reuse the VM and its COW overlay.
python3 -m containment.host.vm create

# Start it in experiment mode (isolated, 0 NICs).
python3 -m containment.host.vm start

# Connect to the headless guest.
virsh -c qemu:///system console fedora-server

# Stop it when finished.
python3 -m containment.host.vm stop
```

The CLI `start` path can create the configured domain when it is absent, but
using `create` explicitly first makes initial provisioning easier to inspect.

### 11. Guest provisioning workflow (temporary network access)

### 11. Guest provisioning and experiment isolation workflow

The project uses a **Two-Key Turn** defense-in-depth design to ensure worm propagation code can never touch an active network:
1. **Outer Boundary (Host Hardware)**: QEMU physically attaches or removes the virtual network adapter.
2. **Inner Boundary (Guest Software)**: The guest OS tracks `/etc/containment/mode` and verifies zero default routes and zero external interfaces before allowing experiment services to launch.

#### Phase 1: Provision the Guest (Temporary Network Access)

Run this once when setting up a fresh VM to install Podman and required packages:

```bash
# 1. On the host: Ensure libvirt's default NAT network is active
sudo virsh -c qemu:///system net-start default 2>/dev/null || true

# 2. On the host: Start the VM in provisioning mode (attaches a single virtio NAT NIC)
python3 -m containment.host.vm start --mode provisioning

# 3. On the host: Verify status (shows "configured_mode": "provisioning", "isolated": false)
python3 -m containment.host.vm status --mode provisioning

# 4. On the host: Connect to the guest serial console (log in as root)
virsh -c qemu:///system console fedora-server

# 5. Inside the guest:
#    Run the automated setup to install Python 3, Podman, and networking tools:
bash /root/provision.sh

#    (Optional) Pre-cache container images for offline experiment use:
bash /root/provision.sh --cache-image docker.io/library/alpine:latest

#    Verify installation:
guest-control status

# 6. Exit the console back to host:
#    Press: Ctrl + ]
```

#### Phase 2: Transition to Isolated Experiment Mode

Once packages are installed, disconnect the VM and lock it down for offline experiments:

```bash
# 1. On the host: Stop the VM
python3 -m containment.host.vm stop

# 2. On the host: Detach the provisioning NIC (locks domain into experiment mode)
python3 -m containment.host.vm detach-nic

# 3. On the host: Start the VM in verified isolated experiment mode (0 NICs)
python3 -m containment.host.vm start

# 4. On the host: Verify domain isolation from the outside
python3 -m containment.host.vm status
# Output shows: "configured_mode": "experiment", "isolated": true, "interfaces": []

# 5. On the host: Connect to the guest console
virsh -c qemu:///system console fedora-server

# 6. Inside the guest: Turn the second key (transition guest mode to experiment)
guest-control set-mode experiment

# 7. Inside the guest: Verify that isolation checks pass
guest-control check-experiment-mode
# Expected output: [ISOLATION OK] Verified isolated experiment mode.

# 8. Inside the guest: Verify routing and interfaces
ip route   # (Empty - no default gateway)
ip link    # (Only 1: lo: - no external interfaces)
guest-control status

# 9. Inside the guest: Verify rootless Podman container execution as 'experiment' user
su - experiment
podman images
podman run --rm experiment-node:latest whoami
# Expected output: nodeuser (proves in-container execution is non-root)

podman run --rm experiment-node:latest id
# Expected output: uid=1000(nodeuser) gid=1000(nodeuser)

# Verify offline loopback ping
podman run --rm --network none experiment-node:latest ping -c 1 127.0.0.1
exit
```

#### How to Reset the VM from Scratch

If you ever want to discard all guest modifications and start completely fresh:
```bash
# 1. Stop and remove the VM domain
python3 -m containment.host.vm force-stop
virsh -c qemu:///system undefine fedora-server --nvram 2>/dev/null || true

# 2. Delete the overlay disk (erases all guest changes; base image remains untouched)
sudo rm -f /var/lib/libvirt/images/project_vms/fedora-server.qcow2

# 3. Create fresh overlay and stage updated guest files
python3 -m containment.host.vm create
sudo virt-customize -a /var/lib/libvirt/images/project_vms/fedora-server.qcow2 \
  --copy-in containment/guest/guest_control.py:/usr/local/bin/ \
  --chmod 0755:/usr/local/bin/guest_control.py \
  --run-command "ln -sf /usr/local/bin/guest_control.py /usr/local/bin/guest-control && ln -sf /usr/local/bin/guest_control.py /usr/local/bin/containment-guest-control" \
  --copy-in containment/guest/provision.sh:/root/ \
  --chmod 0755:/root/provision.sh \
  --copy-in containers:/root/

# 4. Ensure libvirt default NAT network is active (for provisioning mode)
virsh -c qemu:///system net-start default 2>/dev/null || true

# 5. Repeat Phase 1 (Provisioning) and Phase 2 (Experiment isolation) above
```

### Troubleshooting

#### `Requested operation is not valid: network 'default' is not active`

When starting the VM in provisioning mode (`--mode provisioning`), QEMU connects to libvirt's host NAT network. If this network was stopped or not set to autostart:

```bash
virsh -c qemu:///system net-start default
virsh -c qemu:///system net-autostart default
```

Verify it is active with `virsh -c qemu:///system net-list`.

#### `crun: write to /proc/sys/net/ipv4/ping_group_range: Invalid argument`

In rootless containers, subordinate user namespaces map 65,536 IDs (0–65535). Writing an unmapped GID (such as $2^{31}-1$) into `/proc/sys/net/ipv4/ping_group_range` is rejected by the Linux kernel with `EINVAL`. The valid range for rootless Podman containers is `0 65534`, configured in `/etc/containers/containers.conf.d/99-ping.conf`:

```toml
[containers]
default_sysctls = [
  "net.ipv4.ping_group_range=0 65534",
]
```

#### `Domain contains an unexpected device ...`

Libvirt may normalize Q35 domain XML by adding safe platform devices such as
PCI controllers, PS/2 input devices, disabled audio, a memory balloon, and an
iTCO watchdog.

The VM manager validates the normalized XML with a deliberately narrow
allow-list. Do not work around this error by broadly allowing arbitrary libvirt
devices. If a new host/libvirt version produces additional normalized XML,
capture it with:

```bash
virsh -c qemu:///system dumpxml --inactive fedora-server
```

Then review the new elements and add focused regression tests before changing
the validator.

#### `Cannot access storage file ... Permission denied`

For `qemu:///system`, the actual QEMU process runs under an unprivileged
service identity that may be different across distributions. Fedora commonly
uses a QEMU service account, while Ubuntu may use a different libvirt QEMU
identity.

Do not fix this by hard-coding a service UID/GID or by making the image
world-readable/writable.

First rerun the setup command. It repairs the project storage directory to the
portable traversal policy:

```text
owner: invoking user
group: libvirt
mode:  2771
```

Then inspect:

```bash
ls -ld /var/lib/libvirt/images/project_vms
namei -l /var/lib/libvirt/images/project_vms/fedora-server.qcow2
```

On Fedora/SELinux also inspect:

```bash
ls -ldZ /var/lib/libvirt/images/project_vms
ls -lZ /var/lib/libvirt/images/project_vms/fedora-server.qcow2
```

Do not use `chmod 777`, disable SELinux, or disable AppArmor as a workaround.

#### First `create` prints a libvirt "Domain not found" message

The manager intentionally looks up the configured domain before deciding
whether it needs to create it. A missing domain on the first run is expected.
The important result is the command's final exit status and whether the domain
is subsequently defined.

In fish shell:

```fish
echo $status
```

A successful command returns `0`.

#### `Requested operation is not valid: network 'default' is not active`

If starting the VM in provisioning mode (`--mode provisioning`), libvirt's virtual NAT network must be active on the host so QEMU can connect the temporary provisioning NIC.

Start it with:

```bash
virsh -c qemu:///system net-start default
```

To enable autostart on host boot:

```bash
virsh -c qemu:///system net-autostart default
```

#### VM starts but the experiment is not ready

A running Fedora VM only establishes the outer virtualization boundary. Before
running any propagation trial, complete the project's network-isolation,
rootless Podman topology, and fail-closed verification work. The propagation
agent must never be used as a substitute for containment testing.

### Real-host validation completed during development

The current Fedora 44 development path has been exercised successfully on a
real KVM/libvirt host:

```text
setup_host.sh
    -> verified/customized Fedora base image
    -> project storage mode/context repaired

vm create
    -> COW overlay created
    -> headless qemu:///system domain defined

vm start
    -> normalized Q35 XML accepted
    -> VM entered running state

domain inspection
    -> no <interface> element present

virsh console
    -> serial console connected successfully

vm stop
    -> normal shutdown completed
```

This smoke test should be repeated on the Ubuntu lab host class before relying
on that environment for experiments.

## Architecture

```text
Physical CS machine (Ubuntu/Linux)
|
+-- KVM/QEMU + libvirt
    |
    `-- Fedora Server experiment VM
        |   Experiment mode:
        |   - no external virtual NIC
        |   - no NAT
        |   - no bridge to host/campus LAN
        |   - no Internet/default external route
        |
        `-- rootless Podman
            |
            +-- internal experiment network(s)
            |   +-- node-a
            |   +-- node-b
            |   +-- node-c
            |   `-- node-d
            |
            `-- optional internal router/firewall boundary
                for segmentation experiments
```

The physical host may run Ubuntu while the VM runs Fedora Server. The host and guest distributions do not need to match.

## Why KVM/QEMU + libvirt?

KVM provides Linux hardware-assisted virtualization, QEMU provides the virtual hardware, and libvirt provides the management API used by the project.

The project will use **Python libvirt bindings** so VM creation, inspection, startup, shutdown, and safety checks can be automated rather than performed manually through a GUI.

The intended host-side workflow is approximately:

```bash
python containment/start_network.py
python containment/stop_network.py
python containment/reset_network.py
```

`start_network.py` must perform containment checks before the experiment VM is allowed to start.

## Guest OS

The outer guest will use **Fedora Server**.

Fedora Server is appropriate because the VM is intended to be a small, headless containment environment rather than a desktop. It provides the Linux networking stack, systemd, Python, Podman, and packet-analysis tools needed for the project without requiring a graphical desktop.

Initial resource target:

```text
vCPUs:  2
RAM:    4 GiB
Disk:   20-30 GiB
```

These values are starting defaults and should remain configurable.

## Provisioning mode vs. experiment mode

Provisioning and experimentation are intentionally separate states.

### Provisioning mode

Provisioning may temporarily require package/network access to install Fedora updates, Python, Podman, tools, or container images. The benign propagation service must remain disabled during this phase.

- **Host representation**: The VM domain XML may attach a single approved virtio NAT network interface (`--mode provisioning`).
- **Guest representation**: `/etc/containment/mode` is set to `provisioning`.
- **Safety invariant**: Propagation services (`containment-experiment.service`) are disabled and fail closed if invoked during provisioning mode.
- **Image caching**: Container images required for the experiment can be pulled or loaded into local Podman storage (`cache_images.sh`) while temporary access exists.

### Experiment mode

Before any propagation test begins, the provisioning/external interface must be detached.

The experiment-mode state requires the Fedora VM to have **no external virtual NIC attached at all**. Because all experimental hosts live as containers inside the VM, the VM itself does not require Internet or campus-LAN connectivity to perform the experiment.

The experiment must not use:

- libvirt NAT networking;
- a bridged adapter to the host/campus LAN;
- macvtap/direct attachment to a physical interface;
- host networking for containers;
- an external default route.

The physical host controls the VM through libvirt rather than through an SSH network connection to the guest.

### Mode comparison summary

| Control | Provisioning Mode | Experiment Mode (Required for Runs) |
| :--- | :--- | :--- |
| **VM Virtual NICs** | 1 approved virtio NAT NIC | **0 (Zero interfaces attached)** |
| **Guest Default Route** | Allowed for download | **Forbidden** (`0.0.0.0/0` blocked) |
| **Propagation Service** | **Disabled & blocked** | Enabled only after isolation verified |
| **Mode State File** | `/etc/containment/mode` = `provisioning` | `/etc/containment/mode` = `experiment` |
| **Host CLI Switch** | `python3 -m containment.host.vm set-mode provisioning` | `python3 -m containment.host.vm detach-nic` |
| **Guest Isolation Check** | `containment-guest-control get-mode` | `containment-guest-control check-experiment-mode` |

### Guest-side containment enforcement

The guest OS includes a dedicated containment manager:

1. **`containment-guest-control`** (`/usr/local/bin/containment-guest-control`):
   - Reads `/etc/containment/mode`.
   - Inspects `/proc/net/route` to ensure zero default gateways exist before allowing experiment mode.
   - Inspects `/sys/class/net` to confirm no active external NICs (`eth*`, `enp*`, `ens*`) are present.
   - Starts and stops internal Podman experiment containers.
2. **`containment-experiment.service`** (`/etc/systemd/system/containment-experiment.service`):
   - A systemd unit running with `ExecStartPre=/usr/local/bin/containment-guest-control check-experiment-mode`.
   - Blocks automatically if any external interface or default route exists.
   - Kept disabled during provisioning mode to prevent auto-start.

## Containment layers

The project uses defense in depth.

### 1. VM boundary

The Fedora Server VM is the primary containment boundary. In experiment mode it has no external network interface capable of reaching the host LAN or Internet.

### 2. Rootless Podman

Experimental hosts are rootless Podman containers running inside the Fedora VM.

Normal node containers must not use:

- `--privileged`;
- `--network host`;
- externally published ports;
- unnecessary Linux capabilities;
- broad host filesystem mounts.

Containers share the Fedora guest's Linux kernel, which is why the outer VM remains the stronger isolation boundary.

### 3. Application restrictions

The propagation program is a **benign emulator**, not a real exploit-driven worm.

Each container starts with the same Python agent already installed. Infection is represented by a state transition and a defined network message.

The agent must not:

- exploit vulnerabilities;
- copy executable code between systems;
- execute remote shell commands;
- use credentials or passwords to spread;
- scan arbitrary external address space.

The agent should enforce configured experiment CIDR(s) and/or explicit peer lists as an additional safeguard.

### 4. Verification and the Fail-Closed Isolation Invariant

Configuration names such as "private" or "internal" are not sufficient proof of isolation.

#### Why a Private IP Alone Is Not Sufficient Isolation

A common misconception in network containment is that assigning a private IP address
(such as RFC 1918 subnets `192.168.122.0/24` or `10.0.0.0/8`) provides sufficient
isolation. In practice, private IP allocation provides **zero containment**:

1. **Host Kernel SNAT / IP Masquerading**:
   When a virtual NIC is attached to a standard libvirt virtual network (e.g. `default`),
   the host kernel acts as a router with Source Network Address Translation (SNAT/MASQUERADE).
   Outbound TCP/UDP packets generated by a worm inside the guest traverse the virtual
   gateway bridge (`virbr0`) and are translated and forwarded out the host's physical
   network interface onto the campus/home LAN and public Internet.
2. **Local Subnet Scanning & Propagation**:
   Private IP routing permits guest traffic to target other host-connected subnets.
   Malicious propagation or network scanning routines could reach physical workstations,
   networked printers, hypervisors, and storage appliances on the operator's LAN.
3. **Bridge and Macvtap Broadcast Exposure**:
   Attaching a VM to a host bridge (`type='bridge'`) or macvtap device (`type='direct'`)
   places the VM directly onto the physical Layer-2 broadcast domain, completely
   bypassing host routing and firewall inspection.
4. **Software Packet Filtering Fragility**:
   Relying on host software firewalls (`iptables`, `nftables`, `ufw`) to drop outbound
   guest traffic is fragile. Host rules can be flushed, reordered, or replaced when
   system services (such as Docker, Podman, or libvirtd) reload or restart.
5. **Physical Virtual NIC Omission (The Only Safe Invariant)**:
   The only fail-closed containment design is the complete physical omission of virtual
   network interfaces in the VM's libvirt domain XML (zero `<interface>` elements).
   Without a virtual NIC, QEMU allocates no TAP device, no network backend, no packet
   DMA buffers, and no hypercall channels. The guest kernel has only the loopback
   interface (`lo`). It is physically impossible for guest packets to leave the VM.

Before starting an experiment, the project verifies:

- the VM domain has no virtual NIC attached (verified by `containment.host.isolation`);
- no NAT/bridge/direct/macvtap/user/socket interface is present in domain XML;
- the guest has no external/default route (verified by `guest_control check-experiment-mode`);
- containers cannot reach addresses outside the experimental ranges;
- normal containers do not use host networking or published ports;
- a harmless connectivity test produces no experiment traffic on the physical host's external interface.

A failed or inconclusive isolation check must prevent the experiment from starting.

## Internal Podman networks

The first topology should be a flat network:

```text
node-a  node-b  node-c  node-d
   \      |       |      /
      internal flat network
```

The second topology should introduce segmentation:

```text
subnet A                     subnet B
node-a --- node-b      node-c --- node-d
         \              /
          controlled
       routing/firewall
          boundary
```

The same normal node image should be reusable across topologies. Topology should be configuration rather than hard-coded application behavior.

Use container DNS names such as `node-a` and `node-b` where practical instead of coupling the agent to one set of fixed IP addresses.

## Benign propagation model

A node begins in one of two states:

```text
susceptible
infected
```

A seed node begins infected. An infected node may send the experiment's defined infection message to configured peers that are inside the allowed experimental address space.

```text
node-a (infected)
      |
      | benign TCP message
      v
node-b (susceptible -> infected)
      |
      v
node-b begins its configured propagation attempts
```

This gives the project real TCP/UDP networking behavior without implementing remote exploitation or executable transfer.

Useful measurements include:

- infection timestamp per node;
- connection attempts and results;
- infected-host count over time;
- time to a chosen infection threshold;
- systems reached;
- effects of segmentation/firewall rules;
- VM/container CPU and memory utilization where relevant.

## Proposed repository structure

```text
Networking-Worm/
|
+-- containment/
|   +-- README.md
|   +-- start_network.py
|   +-- stop_network.py
|   +-- reset_network.py
|   +-- verify_isolation.py
|   +-- host/
|   |   +-- preflight.py
|   |   `-- vm.py
|   `-- config/
|       `-- vm.toml
|
+-- containers/
|   +-- node/
|   |   `-- Containerfile
|   `-- topologies/
|       +-- flat/
|       `-- segmented/
|
+-- agent/
|   `-- worm_agent.py
|
+-- results/
|   `-- .gitkeep
|
`-- README.md
```

The exact layout may evolve during implementation, but safety and isolation logic should remain separate from the propagation-agent code.

## Startup sequence

```text
start_network.py
      |
      +-- run host preflight
      |
      +-- create VM if needed
      |
      +-- confirm provisioning complete
      |
      +-- inspect libvirt domain XML
      |
      +-- FAIL if any external VM NIC is attached
      |
      +-- run/record isolation checks
      |
      +-- start Fedora VM
      |
      `-- guest locally starts the rootless Podman environment
```

Do not use SSH from the host as the normal experiment-start mechanism. This keeps the outer VM disconnected while still allowing the host to control VM lifecycle through libvirt.

## Reset strategy

Between trials, recreate the experiment containers/networks or restore a known clean VM/container state so prior infection state does not leak into later trials.

Each run should receive a unique run ID and store the topology, configuration, isolation result, timestamps, and event logs needed to reproduce or analyze the run.

## Work items

- #7 — Python KVM/libvirt host preflight
- #8 — Fedora Server VM creation with Python + libvirt
- #9 — Fedora provisioning and provisioning/experiment separation
- #10 — VM network isolation and fail-closed startup
- #11 — Rootless Podman and experiment-node image
- #12 — Reproducible internal Podman topologies
- #13 — Python start/stop/reset orchestration
- #14 — Isolation verification and safety tests
- #15 — Benign Python propagation agent
- #16 — Run logging, metadata, and reset behavior

## Documentation

### KVM / QEMU / libvirt

- libvirt Python bindings: https://libvirt.org/python.html
- libvirt domain XML: https://libvirt.org/formatdomain.html
- libvirt network XML: https://libvirt.org/formatnetwork.html
- libvirt storage: https://libvirt.org/storage.html
- QEMU system documentation: https://www.qemu.org/docs/master/system/introduction.html

### Fedora Server

- Fedora Server documentation: https://docs.fedoraproject.org/en-US/fedora-server/
- Fedora Server download: https://fedoraproject.org/server/download

### Podman

- Podman documentation: https://podman.io/docs
- rootless Podman tutorial: https://github.com/containers/podman/blob/main/docs/tutorials/rootless_tutorial.md
- Podman networks: https://docs.podman.io/en/latest/markdown/podman-network.1.html
- Podman network creation: https://docs.podman.io/en/latest/markdown/podman-network-create.1.html
- Podman systemd/Quadlet: https://docs.podman.io/en/latest/markdown/podman-systemd.unit.5.html

### Python

- Python `socket`: https://docs.python.org/3/library/socket.html
- Python `ipaddress`: https://docs.python.org/3/library/ipaddress.html
- Python `logging`: https://docs.python.org/3/library/logging.html

## Safety rule

**No propagation test should run until the isolation checks pass and the Fedora experiment VM has no external network interface capable of reaching the host LAN or Internet.**
