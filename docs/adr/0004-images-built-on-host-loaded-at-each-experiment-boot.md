# Container images are built on the host and loaded at every experiment boot

Rootless Podman has to create a user namespace, and the kernel refuses `CLONE_NEWUSER` inside a chroot. virt-customize runs `--run-command` in a chroot of the guest disk, so the node and router images can never be built there; the build failed with "cannot clone: Operation not permitted" while provisioning still reported success. We therefore build the images on the host (which has network for base layers), confirm them there, and `podman save` them to one archive, which virt-customize copies into the guest disk before the gold snapshot is taken. At each experiment boot, after the isolation check passes, the guest `podman load`s the archive as `experiment` and confirms each image with `podman image exists` before starting any container. A failed load ends the boot through the existing "experiment did not run" path and powers off (ADR 0003).

## Considered Options

- **Load once in a dedicated provisioning boot, and bake the loaded images into gold.** Faster experiment boots and earlier failure, but it needs boot orchestration, a verdict file read back from the disk, a per-run token against stale verdicts, and a timeout. Rejected as too much machinery for the time it saves.
- **Build in the guest during a boot.** Base layers need network, and a NIC would break the zero-interface rule.
- **Rootful build in the virt-customize appliance.** Fragile without systemd under cgroups-v1, and it still needs a load into rootless storage at boot.
- **Make rootless build work in the appliance (XDG_RUNTIME_DIR, cgroupfs, file events logger).** Ruled out: the chroot restriction is in the kernel, not in Podman's configuration.

## Consequences

- The host needs Podman: `setup_host.py` installs it, and provisioning fails clearly without it.
- Every experiment boot spends extra time loading the images.
- A build failure stops provisioning on the host, but an image that builds yet fails to load in the guest is only discovered at the first experiment, which then reports that it never started.
