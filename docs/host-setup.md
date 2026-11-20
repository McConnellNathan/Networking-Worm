# Host setup and porting

This guide explains what `make setup` does to your machine on each supported Linux distribution,
what `make uninstall` reverts, and how to make setup work on a distribution it does not support
yet. For day-to-day use (running and replaying experiments) see
[experiments.md](experiments.md). For VM configuration and troubleshooting see
[containment/README.md](../containment/README.md).

## 1. Supported hosts

| Host | Package manager | Status |
| --- | --- | --- |
| Fedora 44 | `dnf` | Tested |
| Ubuntu 24.04+ and Debian derivatives (`ID_LIKE=debian` or `ubuntu`) | `apt-get` | Tested |
| CachyOS (`ID=cachyos`) and Arch Linux (`ID=arch`) | `pacman` | **Experimental**: covered by mocked tests, not yet verified on a real host |

Other Arch derivatives (EndeavourOS, Manjaro, …) are **not** detected, even though their
`/etc/os-release` says `ID_LIKE=arch`. Setup stops with "Unsupported host distribution". See
[§4](#4-porting-to-another-distribution).

Every host also needs:

- Python 3.11 or newer.
- Hardware virtualisation: `/dev/kvm` must exist (enable VT-x/AMD-V in the firmware).
- A normal user account with `sudo`. Run every `make` target as that user, never as root.

## 2. What `make setup` does

`make setup` runs `containment/host/setup_host.py`. Every step is idempotent, so rerunning setup
is safe and repairs a half-finished host.

1. **Detect the distribution.** It reads the `ID` and `ID_LIKE` fields of `/etc/os-release` and
   picks `dnf`, `apt-get` or `pacman` (see `parse_os_release`). An unknown ID stops setup before
   anything is installed.
2. **Install packages** (`HOST_PACKAGES`):

   | | Command | Packages |
   | --- | --- | --- |
   | Fedora | `sudo dnf install -y` | `qemu-kvm qemu-img libvirt-daemon-kvm libvirt-client python3-libvirt guestfs-tools curl podman python3-matplotlib` |
   | Ubuntu | `sudo apt-get update`, then `sudo apt-get install -y` | `qemu-system-x86 qemu-utils libvirt-daemon-system libvirt-clients python3-libvirt guestfs-tools curl podman python3-matplotlib` |
   | CachyOS/Arch | `sudo pacman -S --needed --noconfirm` | `qemu-system-x86 qemu-img libvirt libvirt-python guestfs-tools curl podman python-matplotlib dnsmasq` |

   Setup then checks that every tool in `REQUIRED_TOOLS` is on `PATH` (`qemu-system-x86_64`,
   `qemu-img`, `virsh`, `virt-customize`, `virt-copy-out`, `curl`, …).
3. **Enable libvirt** (`LIBVIRT_UNITS`) with `sudo systemctl enable --now`:
   - Ubuntu: the monolithic `libvirtd` daemon.
   - Fedora: the modular sockets `virtqemud.socket`, `virtlogd.socket` and `virtlockd.socket`.
   - CachyOS/Arch: the same, plus `virtnetworkd.socket`, which serves `virsh net-*`.
4. **Join the `libvirt` and `kvm` groups** (`sudo usermod -aG libvirt,kvm $USER`). A login
   session only sees new groups after you log out and back in. The `make` targets don't need
   that: they run through `containment/host/with_host_groups.sh`, which activates the groups with
   `sg`.
5. **Make a host kernel readable.** libguestfs (`virt-customize`, `virt-copy-out`) runs as your
   user and boots the host kernel in a small appliance.
   - Ubuntu installs `/boot/vmlinuz-*` as root-only. Setup runs `chmod 0644` on them and installs
     a kernel hook (`/etc/kernel/postinst.d/zz-networking-worm-guestfs-kernel`) that does the
     same for future kernels.
   - Fedora's kernels are already readable.
   - CachyOS/Arch: see [§3](#3-cachyos-and-arch-notes).

   If no readable kernel is found, setup stops before downloading anything.
6. **Download and verify the Fedora base image** (only when no verified image exists). The SHA-256
   is checked against `IMAGE_SHA256` (the Makefile pins Fedora 44's; verify a different image
   against Fedora's signed CHECKSUM first).
7. **Prepare the storage directory** (`vm.storage_dir`): it is owned by you and the `libvirt`
   group, with mode `2771`. If `restorecon` exists (SELinux hosts such as Fedora), the directory
   and image are relabelled.
8. **Make sure the provisioning network is running.** `make provision` gives the temporary
   provisioning VM one NIC on the libvirt network `vm.provisioning_network` (default
   `default`, libvirt's NAT network). Setup checks it with `virsh net-info`:
   - If it is inactive, setup starts it (`virsh net-start`).
   - If autostart is off, setup turns it on (`virsh net-autostart`) and writes the network's name
     to `<storage_dir>/.setup-autostarted-network`, so `make uninstall` knows to turn it off
     again.
   - If the network is not defined at all, setup stops and names it. Setup never defines a
     network. Define it yourself (libvirt ships the `default` definition), or set
     `vm.provisioning_network` to one that exists.

   Experiment VMs never get a NIC, whatever the state of this network.
9. **Customize the image** with `virt-customize --no-network` (root password, containment
   guest controls) and publish it with a checksum receipt.

### What `make uninstall` reverts

`make uninstall` (`containment/host/teardown_host.py --uninstall`) first does everything
`make clean` does: it removes the VM, its disks and snapshot, the base image and the host Podman
images. Then it:

- disables the libvirt units from step 3;
- removes you from the `libvirt` and `kvm` groups;
- deletes the Ubuntu kernel hook;
- turns off autostart for the provisioning network, **only if setup turned it on** (the marker
  file from step 8). A network that was already autostarted before setup stays autostarted.
  The marker lives in the storage directory, so a `make clean` on its own deletes it: after
  that, `make uninstall` no longer knows setup turned autostart on. Turn it off yourself with
  `sudo virsh -c qemu:///system net-autostart --disable default` if you want it off;
- removes the installed virtualisation packages: `dnf remove`, `apt-get remove --autoremove` or
  `pacman -Rns`. `curl` and `podman` stay installed. `YES=1` adds `-y` (or `--noconfirm`).

`make clean` alone never touches the network, units, groups or packages. Neither target touches
`./experiments` or `./output`.

## 3. CachyOS and Arch notes

- **No partial upgrades.** Arch does not support installing packages against an out-of-date
  package database (`pacman -Sy <pkg>`). Setup therefore runs `pacman -S --needed` without `-y`,
  and never upgrades your system. If pacman fails because the database is stale, setup tells you
  to run `sudo pacman -Syu` yourself, then rerun `make setup`.
- **The kernel lives on the EFI partition.** CachyOS often mounts a FAT EFI partition at `/boot`
  with `fmask=0077`, which makes `/boot/vmlinuz-*` root-only. A `chmod` there would not stick,
  and setup never touches the EFI partition. Arch also keeps a world-readable copy of the running
  kernel at `/usr/lib/modules/$(uname -r)/vmlinuz`. The kernel check passes if either location
  is readable. When only the modules copy is readable, setup, `make provision` and
  `make experiment` set `SUPERMIN_KERNEL` and `SUPERMIN_MODULES` so that libguestfs uses it.
  - This means the running kernel must still have its modules directory. After a kernel
    upgrade, reboot before running `make provision` or `make experiment`.
- **Why `dnsmasq` is installed.** libvirt's NAT network uses dnsmasq for DHCP and DNS. On Fedora
  and Ubuntu the libvirt packages pull it in; Arch's `libvirt` package does not. Arch also defines
  the `default` network but leaves it inactive, which is why setup starts it (step 8).
- **Only provisioning uses NAT.** The provisioning VM uses the NAT network while it installs
  packages. Experiment VMs have no network interface, and isolation checks refuse to start an
  experiment otherwise. Nothing on the Arch path changes those checks.

## 4. Porting to another distribution

Full support needs a code change, because setup refuses any `/etc/os-release` ID it does not
know. Each host assumption lives in one place:

| Assumption | Where | What to do |
| --- | --- | --- |
| Distribution detection | `parse_os_release` in `containment/host/setup_host.py` | Map the new `ID` to a package manager. Prefer matching `ID` exactly, so untested derivatives are refused rather than half-working |
| Package names | `HOST_PACKAGES` in `setup_host.py` | List packages that provide **every** binary in `REQUIRED_TOOLS`, plus the libvirt Python bindings, matplotlib, and dnsmasq if the libvirt package does not depend on it |
| Install command | `install_host_packages` in `setup_host.py` | Add a branch. Never upgrade the whole system without asking |
| libvirt daemons | `LIBVIRT_UNITS` in `setup_host.py` | The modular sockets (`virtqemud.socket`, `virtnetworkd.socket`, `virtlogd.socket`, `virtlockd.socket`) or the monolithic `libvirtd`. Check which units the distro's libvirt package ships |
| Groups | `install_host_packages` (`usermod -aG libvirt,kvm`), `HOST_GROUPS` in `teardown_host.py` | Check that the distro's group names are `libvirt` and `kvm` |
| Provisioning network | `ensure_provisioning_network` in `setup_host.py` | Usually nothing. Confirm that the `default` network is defined after installing libvirt |
| Kernel readability | `ensure_kernel_readable` in `setup_host.py`, `guestfs_kernel_readable` / `guestfs_env` in `containment/host/preflight.py` | Find where the distro installs the kernel and whether a normal user can read it |
| Uninstall | `remove_packages` in `containment/host/teardown_host.py` | Add a branch with the query command (installed or not) and the remove command. An unknown manager raises `TeardownError` |

**Test with mocks first.** The setup tests run the real `setup_host.py` against fake commands
and a fake `/etc/os-release`, so no package is installed and no `sudo` runs:

1. In `tests/test_setup_host.py`, add the package manager's name to the list of fake commands in
   `setUp` and to the pass-through list in `FAKE_COMMAND`.
2. Write a test that sets `self.os_release.write_text("ID=<your id>\n")`, runs `self.run_setup()`
   and checks the exact install command in `self.events()`. Copy the `cachyos` tests.
3. Add uninstall tests in `tests/test_teardown_host.py` (pass `pkg_manager="<manager>"` to
   `run_cli`).
4. Run `python3 -m pytest tests/test_setup_host.py tests/test_teardown_host.py tests/test_preflight.py`.

The overrides `HOST_OS_RELEASE`, `HOST_BOOT_DIR`, `HOST_MODULES_DIR` and
`HOST_KERNEL_POSTINST_DIR` point setup at fixture files instead of the real host's.

**Manual fallback, until the code supports your distribution.** You can prepare the host by hand
to see how far it gets:

1. Install the equivalents of the package list above.
2. `sudo systemctl enable --now` the libvirt units (modular sockets or `libvirtd`).
3. `sudo usermod -aG libvirt,kvm $USER`.
4. `sudo virsh -c qemu:///system net-start default` and
   `sudo virsh -c qemu:///system net-autostart default`.
5. Run `make check-host` to see what is still missing.

`make check-host` checks KVM, libvirt, the kernel and the base image. It does not check the
provisioning network. `make setup` itself will still refuse the unknown ID, and the
checksum-verified base image is only installed by setup, so a fully working host needs the code
change.

## 5. Verifying a new host

This is how CachyOS moves from "experimental" to "tested". Run on the real host, from the
repository root, as your normal user:

```bash
make setup
make check-host          # Expect [HOST READY].
make provision           # Exercises the NAT network and libguestfs.
make experiment TOPOLOGY=flat
make replays             # Sanity check: the experiment replays in the observer.
```

Then revert and check that everything was undone:

```bash
make uninstall
sudo virsh -c qemu:///system net-info default   # Autostart: no (if setup had turned it on)
pacman -Q libvirt qemu-system-x86 dnsmasq       # Each should report "was not found"
```

Note anything that needed a manual fix (an extra package such as `iptables-nft` or `nftables`
for the NAT network, a different package name, a kernel that libguestfs could not use) and update
the code and this guide before marking the host as tested.
