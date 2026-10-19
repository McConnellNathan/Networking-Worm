# PR #19 validation record

## Automated test suite

Run from the repository root:

```bash
python3 -m unittest discover -s tests -v
bash -n containment/host/setup_host.sh
```

The current suite contains **141 test methods**:

- 59 host preflight tests;
- 63 VM manager tests;
- 19 host setup/provisioning tests.

These tests use temporary files and command/libvirt doubles where appropriate.
They do not require a real VM, KVM device, or privileged host mutation.

The suite covers:

- host configuration parsing and validation;
- KVM and libvirt error handling;
- available RAM and storage checks;
- existing-domain lookup and lifecycle behavior;
- QCOW2 format, capacity, backing-chain, checksum, and publication validation;
- strict libvirt domain XML validation;
- rejection of external interfaces and unexpected devices/extensions;
- Fedora and Ubuntu/Debian host setup paths;
- verified image download/customization;
- private guest-password handling;
- unprivileged `virt-customize`;
- portable project-storage permissions;
- SELinux `restorecon` behavior when available;
- reuse of an already verified base image without redownloading it.

Before merging, rerun the full suite on the final branch head and confirm it
finishes with `OK`.

## Real-host Fedora 44 validation

PR #19 has also been exercised on a real Fedora 44 KDE host using system
libvirt and KVM.

The tested lifecycle was:

```text
setup_host.sh
    -> host dependencies available
    -> Fedora Server base image verified and customized
    -> project storage configured
    -> SELinux context restored

preflight.py
    -> qemu:///system connection succeeded
    -> KVM available
    -> configured RAM/disk requirements accepted

vm create
    -> verified base image
    -> created/reused the project QCOW2 overlay
    -> defined the persistent headless Fedora domain

vm start
    -> accepted libvirt-normalized Q35 XML
    -> entered running state

domain inspection
    -> no <interface> element present

virsh console
    -> connected successfully to the Fedora serial console

vm stop
    -> normal shutdown completed
```

Two integration issues found during this validation were fixed and covered by
regression tests:

1. **Libvirt Q35 XML normalization**
   - Fedora/libvirt added expected platform devices such as PS/2 inputs,
     disabled audio, an iTCO watchdog, PCI controllers, and addresses.
   - The validator now accepts only the reviewed safe forms while continuing to
     reject external interfaces, host devices, graphics, extra disks/channels,
     non-Q35 machines, unexpected boot devices, and QEMU extensions.

2. **QEMU storage traversal**
   - The system QEMU runtime could not traverse a project directory using mode
     `2770`.
   - Setup now uses mode `2771`: owner/group retain management access while
     unrelated users receive search/traverse permission only, not directory
     listing or write permission.
   - On SELinux hosts, setup restores the standard libvirt image context when
     `restorecon` is available.

The real Fedora validation confirmed the project directory and overlay used the
`virt_image_t` SELinux type and that the VM could start successfully after the
permission repair.

## What remains an integration boundary

Passing unit tests and the Fedora smoke test do **not** prove the full
Networking-Worm experiment is contained.

Still outside the scope of PR #19:

- rootless Podman experiment nodes;
- internal flat and segmented container networks;
- firewall/IDS experiment rules;
- guest network-route verification;
- automated fail-closed isolation checks;
- benign propagation-agent execution;
- experiment reset and result collection.

Those controls are tracked by the later containment issues. No propagation
experiment should run until the isolation checks for those layers pass.

The Ubuntu/Debian provisioning path is covered by unit tests, but the real-host
lifecycle smoke test should also be repeated on the intended Ubuntu lab-machine
class before relying on that environment for experiments.
