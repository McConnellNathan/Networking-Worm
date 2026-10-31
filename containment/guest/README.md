# Fedora Server Guest Provisioning & Containment Architecture

This directory defines the guest-side software, configuration, and runtime isolation controls for the Fedora Server experiment virtual machine.

## Provisioning Mode vs. Experiment Mode

The testbed operates in two strictly separated modes:

| Property | Provisioning Mode | Experiment Mode |
| :--- | :--- | :--- |
| **Purpose** | Package installation, container image caching, guest setup | Benign propagation experiment execution |
| **External Network** | Temporary NAT interface permitted if required | **Zero external interfaces permitted** |
| **Default Route** | Permitted (to download updates/images) | **Strictly forbidden** (`0.0.0.0/0` blocked) |
| **Propagation Service** | **Disabled & blocked from starting** | Enabled only after isolation verified |
| **Mode State File** | `/etc/containment/mode` (`provisioning`) | `/etc/containment/mode` (`experiment`) |

## The Two-Key Turn Containment Model

Safety is enforced via two independent keys:
1. **Host Key**: `python3 -m containment.host.vm detach-nic` physically disconnects the virtual network card.
2. **Guest Key**: `guest-control set-mode experiment` explicitly transitions the guest software state after verifying zero routes and zero interfaces.

Even if an experiment service attempts to start, it will fail closed unless **both** boundaries confirm isolation.

## Guest Components

### 1. `guest_control.py` (`/usr/local/bin/guest-control`)
A Python 3 utility responsible for:
- Reading and verifying the active containment mode.
- Inspecting `/proc/net/route` to ensure zero default gateways exist before allowing experiment mode.
- Inspecting `/sys/class/net` to ensure zero external network interfaces are active.
- Providing `status` in machine-readable JSON format.

Symlinked to `/usr/local/bin/containment-guest-control` for backwards compatibility.

Commands:
```bash
# Check current mode
guest-control get-mode

# Verify isolation (exits 0 if safe, 1 if unsafe)
guest-control check-experiment-mode

# Switch mode (validates isolation if switching to experiment)
guest-control set-mode experiment

# Inspect status
guest-control status
```

### 2. `containment-experiment.service`
Located at `/etc/systemd/system/containment-experiment.service`.
A systemd unit for the internal experiment environment:
- Has `ExecStartPre=/usr/local/bin/guest-control check-experiment-mode`.
- If the VM is in provisioning mode or has an external network connection, the pre-check fails closed, preventing the service from launching.
- The unit is disabled by default during provisioning.

### 3. `provision.sh`
A single script that automates package installation (`python3`, `podman`, `iproute`, `iputils`, `tcpdump`), installs guest control scripts, and optionally caches container images for offline experiment execution:

```bash
# Standard package installation & guest control setup
bash containment/guest/provision.sh

# Provision and cache container images in one step
bash containment/guest/provision.sh --cache-image docker.io/library/alpine:latest
```
