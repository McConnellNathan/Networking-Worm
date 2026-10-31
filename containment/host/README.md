# Containment VM infrastructure

`vm.py` manages one headless Fedora KVM domain using the shared
`containment/config/vm.toml` and host preflight module. Creation and startup
validate host capability, domain XML, and offline QCOW2 images. The manager
does not start a propagation experiment or prove guest/container isolation.

## Run the tests first

From the repository root, with Linux and Python 3.11+:

```bash
python3 -m unittest discover -s tests -v
```

Tests do not need libvirt, QEMU, or privileged commands. See
[tests/README.md](../../tests/README.md) for selection and coverage commands.

## Provision a verified Fedora base image

This is an explicit operator action on an authorized Ubuntu, Debian, or Fedora
host. The script installs packages, changes group/storage permissions, and
enables libvirt; unit tests replace these operations with inert command doubles. It requires
Bash, Python 3.11+, `curl`, and working `sudo` before execution.

The script reads `/etc/os-release` to select the host package manager. Ubuntu
and Debian use `apt` with `qemu-kvm`, `qemu-utils`,
`libvirt-daemon-system`, `libvirt-clients`, `python3-libvirt`, and
`guestfs-tools`; it enables `libvirtd`. Fedora uses `dnf` with `qemu-kvm`,
`qemu-img`, `libvirt-daemon-kvm`, `libvirt-client`, `python3-libvirt`, and
`guestfs-tools`; it enables the modular `virtqemud.socket`,
`virtlogd.socket`, and `virtlockd.socket` units. The Fedora package set
provides `qemu-system-x86_64`, `qemu-img`, `virsh`, and `virt-customize`,
which the script checks after installation. For new images, unsupported
distributions or missing package managers stop with an error before download.
See the [libvirt daemon guide](https://libvirt.org/daemons.html) for the service
layout.

1. Obtain the intended Fedora Server QCOW2 image URL and its signed checksum
   from Fedora. Authenticate the checksum using Fedora's published signing
   keys and [official verification procedure](https://fedoraproject.org/security/).
2. Supply the verified SHA256 for that exact image. If the signed manifest uses
   another hash algorithm, first verify the local download against that signed
   manifest, then compute its SHA256 for this script. A digest calculated from
   an unauthenticated download is not proof of its origin.
3. Set `vm.base_image_path` and `vm.storage_dir` in the shared configuration.
   Use storage managed by the host administrator and accessible to libvirt's
   QEMU process. The script checks that every parent of the base image and
   project storage allows search (execute) access to other users; inspect and
   correct a restrictive parent before rerunning if this check fails.
4. Run the script from the repository root, substituting the verified values:

```bash
bash containment/host/setup_host.sh \
  --image-url 'https://YOUR-VERIFIED-FEDORA-MIRROR/IMAGE.qcow2' \
  --sha256 'YOUR_VERIFIED_64_HEX_DIGIT_SHA256'
```

The script downloads into a private temporary directory and checks the hash
before customization. It prompts for a serial-console root password and passes
it to `virt-customize` through a mode-0600 file, with shell tracing disabled.
The password is not placed in process arguments or environment variables.
Temporary files are removed on normal failure or exit; an uncatchable SIGKILL
or power loss still requires inspecting abandoned temporary files.
Customization uses `--no-network`; this controls the customization appliance,
not the future guest's networking. See [virt-customize documentation](https://libguestfs.org/virt-customize.1.html).

The project storage directory is owned by the invoking user and `libvirt`
group with mode `2771`: the owner and group can manage files, while other
users can only traverse the directory, without listing or writing it. System
libvirt may run QEMU under a different unprivileged account on Fedora and
Ubuntu, so the script does not hard-code that account. Libvirt manages access
to the disk itself; the overlay remains mode `0640`. See [libvirt's directory
permission guidance](https://www.libvirt.org/drvqemu.html#securitydac).
When `restorecon` is available, setup restores the standard SELinux context
on the project directory and newly published base image and receipt. It does
not recursively relabel existing VM disks or change AppArmor policy.

Publication never replaces an existing image. The script writes
`BASE_IMAGE_PATH.sha256` containing the **post-customization** digest, which the
VM manager checks before offline image use. The image and receipt must remain
under trusted administrator control: a local receipt detects changes but is
not itself a signed provenance record. Keep the authenticated Fedora checksum
with your provisioning records. Existing images without a matching receipt
are refused; do not bless an unknown image by simply hashing it. Provision a
new verified base at a new configured path instead. An interrupted publication
may leave an image without a receipt; inspect it before recovery.

An existing image with a valid receipt is reused without reinstalling packages
or customizing the image. Rerunning setup also repairs the project directory's
ownership, mode, and available SELinux context without replacing existing
images. Refresh group membership after the initial setup by logging
out and back in. No fixed/default guest password is supplied.

## Manage the VM

Run from the repository root (direct script execution is also supported):

```bash
python3 -m containment.host.vm create
python3 -m containment.host.vm start
python3 -m containment.host.vm stop
python3 -m containment.host.vm force-stop
```

Omitting the action means `create`. Use `--config /path/to/vm.toml` to select
another configuration. Invalid commands fail before a manager is constructed.
`force-stop` destroys the running VM process and can lose unflushed guest data;
it does not delete the domain or its disk.

Creation and startup call shared preflight with the full configuration,
including its thin-disk threshold. They never fall back to software emulation.
Stop commands only look up and stop an existing matching domain: they do not
run resource preflight, create directories/disks, or define missing domains.
Only libvirt's `VIR_ERR_NO_DOMAIN` means “absent”; other lookup failures abort.

Existing domains must match the configured KVM identity, memory, vCPUs,
emulator, and disk. Both live and persistent XML are inspected. Unknown device
channels, external interfaces, QEMU XML extensions, and non-PTY consoles are
rejected. Mismatched domains are never silently redefined. Stop also refuses a
mismatched domain; an administrator must inspect and manage that domain
explicitly, rather than relying on its matching name.

Offline base and overlay checks require QCOW2, the configured virtual capacity
(overlay exactly matches; base may be smaller), the expected backing file, and
no external data files, encryption, or snapshots. `qemu-img check` runs without
repair or force-share options. A validated new disk is published without
replacing an existing target; a definition failure retains it for inspection
and retry. Existing disks are never automatically repaired, resized, or deleted.
[QEMU cautions against inspecting images being changed by another process](https://www.qemu.org/docs/master/tools/qemu-img.html).
For an already running matching domain, create/start is a no-op after XML
validation; it makes no claim about current disk integrity and does not perform
offline checks on the running image.

Python callers should use the connection-owning context manager:

```python
from containment.host.vm import ProjectVMManager

with ProjectVMManager() as manager:
    manager.create_and_define_vm()
```

## VM network isolation and fail-closed startup

Experiment mode enforces strict **hardware-level network isolation**. The Fedora Server
VM must have zero attached network interfaces during experiment execution.

### Why a Private IP Alone Is Not Sufficient Isolation

A common assumption in virtualization is that assigning a private IP address (such
as RFC 1918 subnets `192.168.122.0/24` or `10.0.0.0/8`) provides sufficient network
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

All multi-node worm propagation experiments run inside isolated rootless Podman container
networks inside the guest.

### Host Isolation Enforcer (`containment/host/isolation.py`)

The standalone isolation module provides fail-closed audit and verification functions:

- `audit_domain_interfaces(xml)`: Inspects domain XML and extracts all network
  devices (`network`, `bridge`, `direct`/macvtap, `user`/slirp, `ethernet`, `vhostuser`,
  socket tunnels, and PCI `hostdev` passthrough).
- `verify_domain_isolation(xml, mode="experiment")`: Enforces that experiment mode
  has exactly 0 interfaces. If any interface device is detected, raises `IsolationError`
  with a detailed breakdown of all detected interfaces and blocks VM startup.
- `format_isolation_summary(report)`: Generates operator-facing isolation logs.

In Python, callers can audit or enforce isolation directly:

```python
from containment.host.isolation import verify_domain_isolation, IsolationError

try:
    report = verify_domain_isolation(domain.XMLDesc(0), mode="experiment")
    print(f"[ISOLATION OK] {report['summary']}")
except IsolationError as exc:
    print(f"[ISOLATION BLOCKED] Startup refused: {exc}")
```

### Provisioning vs. Experiment Mode Commands

```bash
# Ensure libvirt default NAT network is active (required for provisioning mode)
virsh -c qemu:///system net-start default 2>/dev/null || true

# Check current VM definition, running state, mode, and isolation
python3 -m containment.host.vm status

# Start the VM in provisioning mode (with a temporary virtio NAT NIC)
python3 -m containment.host.vm start --mode provisioning

# Detach the provisioning NIC and transition back to experiment mode
python3 -m containment.host.vm detach-nic

# Switch between modes explicitly
python3 -m containment.host.vm set-mode experiment
python3 -m containment.host.vm set-mode provisioning
```

`start_vm()` alone requires an existing domain. The CLI `start` action creates
one if absent, then performs startup validation. No manager method changes
host networking. Use `virsh -c qemu:///system console fedora-server` for the
serial console and the password chosen during provisioning; Ctrl+] exits it.

## Integration boundaries

The strict XML policy may require a reviewed update for additional libvirt
normalization or intentional devices. Real QEMU/libvirt validation, Fedora
customization, security labels, and QEMU-user storage access remain integration
checks on an authorized host. Operations assume trusted host administrators and
no concurrent out-of-band XML/image changes; checks are not a transaction with
libvirt and do not reserve host resources. Full network isolation verification
and experiment startup gating remain issues #10 and #14.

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
