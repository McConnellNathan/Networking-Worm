"""Orchestration helpers for starting, stopping, and resetting the testbed VM."""

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

if __package__:
    from . import isolation, preflight, vm
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from containment.host import isolation, preflight, vm

from containers.topologies import manager as topology_manager  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]

# The chosen topology's TOML is uploaded here before every boot, and
# /etc/containment/topology names this path. The guest never sees a host path,
# and a topology added after provisioning still runs.
GUEST_TOPOLOGY_FILE = "/etc/containment/topology.toml"
# Copied into the guest next to containers/ and baked into the node image.
AGENT_SOURCES = (
    "node.py", "observer.py", "experiment_names.py", "experiment_library.py", "observer_ui.html", "protocol", "infections",
)
# Everything auto_provision_vm copies into the gold snapshot. Its fingerprint is
# saved next to the gold disk so `make experiment` can tell when it is stale.
PROVISION_INPUTS = (*AGENT_SOURCES, "containers", "containment/guest")
# Rootless Podman cannot build inside virt-customize's chroot, so the images are
# built on the host and loaded in the guest at every experiment boot (ADR 0004).
# The guest reads the archive from the same path (guest_control.IMAGE_ARCHIVE).
GUEST_IMAGE_DIR = "/var/lib/containment"
GUEST_IMAGE_ARCHIVE = f"{GUEST_IMAGE_DIR}/images.tar"
# Every tag build_image_archive leaves in the host's rootless Podman; teardown removes them.
HOST_IMAGE_TAGS = (
    "experiment-node:0.1.0", "experiment-node:latest",
    "boundary-router:0.1.0", "boundary-router:latest",
)
DEFAULT_SHUTDOWN_TIMEOUT = 5.0
DEFAULT_POLL_INTERVAL = 0.25
DEFAULT_CONFIG_PATH = preflight.DEFAULT_CONFIG_PATH


class OrchestrationError(Exception):
    pass


class ProvisioningIncompleteError(OrchestrationError):
    pass


def _is_provision_input(rel_path):
    """False for files under the inputs that never reach the gold snapshot as code."""
    if "__pycache__" in rel_path.parts or rel_path.suffix == ".pyc":
        return False
    # Topology TOMLs are uploaded before every boot (stage_topology_configuration).
    return not (rel_path.parts[:2] == ("containers", "topologies") and rel_path.suffix == ".toml")


def fingerprint_inputs(repo_root):
    """Map each file provisioning bakes into the gold snapshot to its SHA-256.

    Keys are repo-relative POSIX paths. A missing input is simply absent, so the
    comparison with a receipt reports it as removed.
    """
    repo_root = Path(repo_root)
    fingerprint = {}
    for name in PROVISION_INPUTS:
        source = repo_root / name
        files = [source] if source.is_file() else sorted(p for p in source.rglob("*") if p.is_file())
        for path in files:
            rel_path = path.relative_to(repo_root)
            if _is_provision_input(rel_path):
                fingerprint[rel_path.as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return dict(sorted(fingerprint.items()))


def get_gold_disk_path(target_disk, vm_name):
    return target_disk.with_name(f"{vm_name}.provisioned.qcow2")


def get_provisioned_marker_path(target_disk, vm_name):
    return target_disk.with_name(f"{vm_name}.provisioned")


def _configured_target_disk(config_path=None):
    """The VM disk path and VM name from vm.toml, without opening libvirt."""
    cfg = preflight.load_vm_config(config_path or preflight.DEFAULT_CONFIG_PATH)["vm"]
    return Path(cfg["storage_dir"]) / f"{cfg['name']}.qcow2", cfg["name"]


def is_provisioned(config_path=None):
    """True when the gold snapshot exists. Reads vm.toml only; no libvirt needed.

    Only the gold snapshot counts: every experiment resets the VM disk from it,
    and without it the reset recreates an unprovisioned disk from the base image.
    """
    target_disk, vm_name = _configured_target_disk(config_path)
    return get_gold_disk_path(target_disk, vm_name).is_file()


def get_inputs_receipt_path(target_disk, vm_name):
    """Where the fingerprint of the gold snapshot's provisioning inputs is kept."""
    return target_disk.with_name(f"{vm_name}.provisioned.qcow2.inputs.json")


def save_inputs_receipt(target_disk, vm_name, fingerprint):
    get_inputs_receipt_path(target_disk, vm_name).write_text(
        json.dumps({"files": fingerprint}, indent=2) + "\n", encoding="utf-8",
    )


def _load_inputs_receipt(receipt):
    """The recorded fingerprint, or None when the receipt is missing or unreadable."""
    try:
        files = json.loads(receipt.read_text(encoding="utf-8"))["files"]
    except (OSError, ValueError, TypeError, KeyError):
        return None
    if not isinstance(files, dict):
        return None
    return files


def provisioning_state(config_path=None, repo_root=None):
    """Whether the gold snapshot is ``"missing"``, ``"stale"`` or ``"current"``.

    Returns ``(state, changed)``. ``changed`` lists the repo-relative paths added,
    removed or modified since the gold snapshot was provisioned; it is empty unless
    the state is stale. Reads vm.toml and the repo only; no libvirt needed.
    """
    target_disk, vm_name = _configured_target_disk(config_path)
    if not get_gold_disk_path(target_disk, vm_name).is_file():
        return "missing", []
    recorded = _load_inputs_receipt(get_inputs_receipt_path(target_disk, vm_name))
    if recorded is None:
        return "stale", ["(no fingerprint recorded)"]
    current = fingerprint_inputs(repo_root or REPO_ROOT)
    changed = sorted(path for path in recorded.keys() | current.keys() if recorded.get(path) != current.get(path))
    return ("stale", changed) if changed else ("current", [])


def inspect_disk_provisioning(target_disk, runner=None):
    virt_ls = shutil.which("virt-ls")
    if not virt_ls or not target_disk.is_file():
        return False
    cmd = [virt_ls, "-a", str(target_disk), "/home"]
    exec_func = runner or subprocess.run
    try:
        res = exec_func(cmd, capture_output=True, text=True, check=False)
        if res.returncode == 0 and "experiment" in res.stdout:
            return True
    except (OSError, subprocess.SubprocessError):
        pass
    return False


def check_provisioning_complete(
    target_disk,
    vm_name,
    require_gold_disk=False,
    auto_detect=True,
    runner=None,
):
    gold_disk = get_gold_disk_path(target_disk, vm_name)
    marker = get_provisioned_marker_path(target_disk, vm_name)
    if gold_disk.is_file() or marker.is_file():
        return True
    if require_gold_disk:
        return False
    if auto_detect and target_disk.is_file() and inspect_disk_provisioning(target_disk, runner=runner):
        mark_provisioning_complete(target_disk, vm_name, create_gold_snapshot=False)
        return True
    return False


def build_image_archive(repo_root, archive, podman, runner=None):
    """Build the experiment images on the host, confirm them, and save them to one archive.

    Raises OrchestrationError naming the step that failed; nothing is saved then.
    """
    exec_func = runner or subprocess.run
    containers = repo_root / "containers"
    # The node image bakes in the messaging code, so its context is the repo root.
    builds = {
        "experiment-node:latest": [
            podman, "build", "-f", str(containers / "node" / "Containerfile"),
            "-t", "experiment-node:0.1.0", "-t", "experiment-node:latest", str(repo_root),
        ],
        "boundary-router:latest": [
            podman, "build", "-t", "boundary-router:0.1.0", "-t", "boundary-router:latest",
            str(containers / "topologies" / "segmented" / "router"),
        ],
    }
    def run(cmd, failure):
        try:
            exec_func(cmd, check=True)
        except (subprocess.CalledProcessError, OSError) as exc:
            raise OrchestrationError(f"{failure}: {exc}") from exc

    for image, cmd in builds.items():
        print(f"Building {image} on the host...", flush=True)
        run(cmd, f"Building {image} on the host failed")
    for image in builds:
        run([podman, "image", "exists", image], f"Image {image} is missing on the host after the build")
    run([podman, "save", "-m", "-o", str(archive), *builds], f"Saving the images to {archive} failed")


def auto_provision_vm(config_path=None, runner=None):
    """Provision the VM disk using virt-customize and create the gold snapshot.

    Refuses while the VM is running (writing to a live disk corrupts it). When a
    gold snapshot already exists, the disk is first restored from it, so
    re-provisioning never bakes the previous experiment's state into the new gold.
    """
    cfg_path = config_path or preflight.DEFAULT_CONFIG_PATH
    with vm.ProjectVMManager(cfg_path, mode=vm.MODE_EXPERIMENT) as manager:
        target_disk = Path(manager._get_target_disk_path())
        domain = manager.get_domain()
        if domain is not None and domain.isActive():
            raise OrchestrationError(
                f"VM '{manager.vm_name}' is running; provisioning would corrupt its disk.\n"
                "Stop it first: python3 containment/stop_network.py"
            )
        # A failed provision must not leave a receipt saying the old gold matches.
        get_inputs_receipt_path(target_disk, manager.vm_name).unlink(missing_ok=True)
        gold_disk = get_gold_disk_path(target_disk, manager.vm_name)
        if gold_disk.is_file():
            shutil.copyfile(gold_disk, target_disk)
        if not target_disk.is_file():
            manager.create_and_define_vm()

        virt_cust = shutil.which("virt-customize")
        if not virt_cust:
            raise OrchestrationError(
                "virt-customize is required for automated guest provisioning.\n"
                "Install it with: sudo apt install guestfs-tools (or dnf install guestfs-tools)"
            )

        podman = shutil.which("podman")
        if not podman:
            raise OrchestrationError(
                "Podman is required on the host to build the experiment container images.\n"
                "Install it with: make setup (or sudo dnf install podman / sudo apt install podman)"
            )

        repo_root = REPO_ROOT
        # Taken before the slow build, so an edit made meanwhile shows as stale next time.
        fingerprint = fingerprint_inputs(repo_root)
        guest_dir = repo_root / "containment" / "guest"
        containers_dir = repo_root / "containers"

        print(f"\nRunning automated guest provisioning on '{target_disk}'...")
        cmd = [
            virt_cust,
            "-a", str(target_disk),
        ]

        # Stage updated guest scripts, systemd units, and containers
        if (guest_dir / "guest_control.py").is_file():
            cmd.extend([
                "--copy-in", f"{guest_dir / 'guest_control.py'}:/root/",
                "--chmod", "0755:/root/guest_control.py",
                "--copy-in", f"{guest_dir / 'guest_control.py'}:/usr/local/bin/",
                "--chmod", "0755:/usr/local/bin/guest_control.py",
                "--run-command", (
                    "ln -sf /usr/local/bin/guest_control.py /usr/local/bin/guest-control && "
                    "ln -sf /usr/local/bin/guest_control.py /usr/local/bin/containment-guest-control"
                ),
            ])
        if (guest_dir / "containment-experiment.service").is_file():
            cmd.extend([
                "--copy-in", f"{guest_dir / 'containment-experiment.service'}:/etc/systemd/system/",
                "--chmod", "0644:/etc/systemd/system/containment-experiment.service",
            ])
        if containers_dir.is_dir():
            cmd.extend([
                "--copy-in", f"{containers_dir}:/root/",
            ])
        # The node image bakes in the messaging code, so the guest needs it too.
        for name in AGENT_SOURCES:
            if not (repo_root / name).exists():
                raise OrchestrationError(f"Messaging code '{name}' is missing from {repo_root}.")
            cmd.extend(["--copy-in", f"{repo_root / name}:/root/"])

        exec_func = runner or subprocess.run
        # The temporary directory, and the archive in it, is removed on every path.
        with tempfile.TemporaryDirectory(prefix="containment-images-") as tmp:
            archive = Path(tmp) / "images.tar"
            build_image_archive(repo_root, archive, podman, runner=exec_func)
            # Copied in before the provision step, which fails closed without it.
            cmd.extend([
                "--mkdir", GUEST_IMAGE_DIR,
                "--copy-in", f"{archive}:{GUEST_IMAGE_DIR}",
                "--chmod", f"0644:{GUEST_IMAGE_ARCHIVE}",
                "--network",
                "--run-command", "python3 /root/guest_control.py provision",
            ])
            exec_func(cmd, check=True)

        gold_disk = mark_provisioning_complete(target_disk, manager.vm_name, create_gold_snapshot=True)
        save_inputs_receipt(target_disk, manager.vm_name, fingerprint)

        return {
            "status": "provisioned",
            "vm_name": manager.vm_name,
            "target_disk": str(target_disk),
            "gold_disk": str(gold_disk),
            "message": "Automated guest provisioning complete. Gold snapshot created.",
        }


def mark_provisioning_complete(
    target_disk,
    vm_name,
    create_gold_snapshot=True,
):
    marker = get_provisioned_marker_path(target_disk, vm_name)
    marker.write_text(
        json.dumps({
            "vm_name": vm_name,
            "target_disk": str(target_disk),
            "timestamp": datetime.now().isoformat(),
            "status": "provisioned",
        }, indent=2),
        encoding="utf-8",
    )
    if create_gold_snapshot and target_disk.is_file():
        # Only auto_provision_vm knows what was baked in; it records that afterwards.
        get_inputs_receipt_path(target_disk, vm_name).unlink(missing_ok=True)
        gold_disk = get_gold_disk_path(target_disk, vm_name)
        shutil.copyfile(target_disk, gold_disk)
        return gold_disk
    return marker


def resolve_topology(topology):
    """Return the TOML path of a valid topology name or path.

    Raises OrchestrationError, chained to the cause, for a topology that is
    missing, unreadable or fails validation.
    """
    if not topology:
        raise OrchestrationError("No topology was given.")
    try:
        path = topology_manager.find_topology_file(topology)
        topology_manager.load_topology(path)
        return path
    except (OSError, ValueError) as error:
        raise OrchestrationError(f"Invalid topology '{topology}': {error}") from error


def stage_topology_configuration(
    target_disk,
    topology,
    runner=None,
):
    """Upload the topology's TOML into the offline guest disk. Fails closed.

    ``topology`` is a name under containers/topologies/ or a path to a TOML.
    Without virt-customize, or when it fails, the guest would run whatever
    topology it was last given, so this raises instead.
    """
    source = resolve_topology(topology)
    virt_cust = shutil.which("virt-customize")
    if not virt_cust:
        raise OrchestrationError(
            "virt-customize is required to stage the topology into the VM disk.\n"
            "Install it with: make setup (or sudo dnf install guestfs-tools)"
        )
    cmd = [
        virt_cust,
        "-a", str(target_disk),
        "--mkdir", str(Path(GUEST_TOPOLOGY_FILE).parent),
        "--upload", f"{source}:{GUEST_TOPOLOGY_FILE}",
        "--chmod", f"0644:{GUEST_TOPOLOGY_FILE}",
        "--write", f"/etc/containment/topology:{GUEST_TOPOLOGY_FILE}",
    ]
    exec_func = runner or subprocess.run
    try:
        exec_func(cmd, check=True, capture_output=True, text=True)
    except (OSError, subprocess.SubprocessError) as error:
        raise OrchestrationError(f"Could not stage topology '{topology}' into {target_disk}.") from error

    # Host-side record of what the guest was given (read by the status check).
    shown = str(source) if Path(topology).is_file() else topology
    target_disk.with_suffix(".topology").write_text(f"{shown}\n", encoding="utf-8")


def archive_previous_run_logs(
    storage_dir,
    vm_name,
    archive_dir=None,
):
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest_root = archive_dir or (Path.cwd() / "experiments" / "runs" / timestamp)

    log_sources = [
        storage_dir / "logs",
        storage_dir / f"{vm_name}-logs",
        Path.cwd() / "containers" / "logs",
    ]

    archived_any = False
    for src in log_sources:
        if src.is_dir() and any(src.iterdir()):
            dest_root.mkdir(parents=True, exist_ok=True)
            for item in src.iterdir():
                dest_item = dest_root / item.name
                if item.is_dir():
                    shutil.copytree(item, dest_item, dirs_exist_ok=True)
                else:
                    shutil.copy2(item, dest_item)
            archived_any = True

    if archived_any:
        return dest_root

    dest_root.mkdir(parents=True, exist_ok=True)
    meta = dest_root / "run_info.json"
    meta.write_text(
        json.dumps({
            "vm_name": vm_name,
            "reset_timestamp": timestamp,
            "note": "Clean experiment reset executed; no unarchived log files found.",
        }, indent=2),
        encoding="utf-8",
    )
    return dest_root


def start_experiment_network(
    config_path=None,
    topology=None,
    require_provisioned=True,
    mark_provisioned=False,
    runner=None,
):
    """Start the VM and chosen topology in isolated experiment mode.

    ``topology`` is a name under containers/topologies/ or a path to a TOML.
    It is validated before the VM is touched.
    """
    resolve_topology(topology)

    # 1. Preflight checks
    cfg_path = config_path or preflight.DEFAULT_CONFIG_PATH
    preflight.run_preflight(config_path=cfg_path)

    # 2. VM Manager setup
    with vm.ProjectVMManager(cfg_path, mode=vm.MODE_EXPERIMENT) as manager:
        target_disk = Path(manager._get_target_disk_path())

        # Create or define VM if not present
        domain = manager.get_domain()
        if domain is None:
            manager.create_and_define_vm()
            domain = manager.get_domain()

        if domain is None:
            raise OrchestrationError(f"Failed to define or locate domain '{manager.vm_name}'.")

        # 3. Mark provisioned or verify provisioning
        if mark_provisioned and target_disk.is_file():
            mark_provisioning_complete(target_disk, manager.vm_name)

        if require_provisioned and not mark_provisioned:
            is_prov = check_provisioning_complete(target_disk, manager.vm_name)
            if not is_prov:
                raise ProvisioningIncompleteError(
                    f"Domain '{manager.vm_name}' exists but has not completed guest provisioning.\n"
                    "Guest provisioning installs Podman, the experiment user, and container images.\n\n"
                    "If you have already provisioned this VM previously, you can mark it ready with:\n"
                    "  python3 containment/start_network.py --mark-provisioned\n\n"
                    "Otherwise, run the guest provisioning workflow:\n"
                    "  python3 -m containment.host.vm start --mode provisioning\n"
                    f"  virsh -c qemu:///system console {manager.vm_name}\n"
                    "After provisioning completes, detach the NIC to create the gold snapshot:\n"
                    "  python3 -m containment.host.vm detach-nic"
                )

        # 4. Fail-closed isolation verification (must have 0 NICs)
        xml_desc = domain.XMLDesc(0)
        report = isolation.verify_domain_isolation(xml_desc, mode=isolation.MODE_EXPERIMENT)
        if not report.get("isolated"):
            raise isolation.IsolationError(
                f"Domain '{manager.vm_name}' is not isolated: {report.get('summary')}"
            )

        import hashlib
        xml_hash = hashlib.sha256(xml_desc.strip().encode("utf-8")).hexdigest()
        report["xml_hash"] = xml_hash

        # Check inactive definition as well
        try:
            import libvirt
            inactive_xml = domain.XMLDesc(libvirt.VIR_DOMAIN_XML_INACTIVE)
            isolation.verify_domain_isolation(inactive_xml, mode=isolation.MODE_EXPERIMENT)
        except isolation.IsolationError:
            raise
        except Exception:  # noqa: BLE001, S110
            pass

        # 5. Stage topology
        stage_topology_configuration(target_disk, topology, runner=runner)

        # 6. Start the VM through libvirt
        manager.start_vm(verbose=False)

        result = {
            "status": "started",
            "vm_name": manager.vm_name,
            "mode": vm.MODE_EXPERIMENT,
            "topology": topology,
            "isolation": report,
            "xml_hash": xml_hash,
            "active": True,
            "console_cmd": f"virsh -c qemu:///system console {manager.vm_name}",
        }
        return result


def stop_experiment_network(
    config_path=None,
    timeout=DEFAULT_SHUTDOWN_TIMEOUT,
    force=False,
    poll_interval=DEFAULT_POLL_INTERVAL,
):
    """Cleanly stop the experiment VM through libvirt with auto-fallback to forced stop."""
    cfg_path = config_path or preflight.DEFAULT_CONFIG_PATH
    with vm.ProjectVMManager(cfg_path, mode=vm.MODE_EXPERIMENT) as manager:
        domain = manager.get_domain()
        if domain is None:
            return {"status": "absent", "vm_name": manager.vm_name, "active": False, "message": "Domain does not exist."}

        try:
            is_active = domain.isActive()
        except Exception as exc:
            raise OrchestrationError(f"Cannot inspect domain state '{manager.vm_name}': {exc}") from exc

        if not is_active:
            return {"status": "stopped", "vm_name": manager.vm_name, "active": False, "message": "Domain is already stopped."}

        # Immediate kill
        if force or timeout <= 0:
            manager.stop_vm(force=True)
            return {"status": "stopped", "vm_name": manager.vm_name, "active": False, "forced": True, "message": "Domain force-stopped immediately."}

        # Graceful ACPI shutdown with timeout
        manager.stop_vm(force=False)
        start_time = time.time()
        stopped_cleanly = False

        while time.time() - start_time < timeout:
            try:
                if not domain.isActive():
                    stopped_cleanly = True
                    break
            except Exception:  # noqa: BLE001
                stopped_cleanly = True
                break
            time.sleep(poll_interval)

        if not stopped_cleanly:
            # Automatic fallback to destroy
            manager.stop_vm(force=True)
            return {
                "status": "stopped",
                "vm_name": manager.vm_name,
                "active": False,
                "forced": True,
                "message": f"Graceful shutdown timed out after {timeout}s; forced stop executed.",
            }

        return {
            "status": "stopped",
            "vm_name": manager.vm_name,
            "active": False,
            "forced": False,
            "message": "Domain shut down cleanly.",
        }


def wait_for_vm_off(
    config_path=None,
    timeout=600.0,
    poll_interval=2.0,
    sleep=time.sleep,
    clock=time.monotonic,
):
    """Wait until the guest has powered the VM off. Read-only: nothing is stopped.

    Returns True when the VM is off, False when ``timeout`` seconds passed first.
    """
    cfg_path = config_path or preflight.DEFAULT_CONFIG_PATH
    with vm.ProjectVMManager(cfg_path, mode=vm.MODE_EXPERIMENT) as manager:
        domain = manager.get_domain()
        if domain is None:
            return True
        deadline = clock() + timeout
        while True:
            try:
                if not domain.isActive():
                    return True
            except Exception as exc:
                raise OrchestrationError(f"Cannot inspect domain state '{manager.vm_name}': {exc}") from exc
            if clock() >= deadline:
                return False
            sleep(poll_interval)


def reset_experiment_network(
    config_path=None,
    archive=True,
    archive_dir=None,
    force=True,
):
    """Reset the testbed to a clean state by restoring from gold overlay snapshot."""
    cfg_path = config_path or preflight.DEFAULT_CONFIG_PATH

    # 1. Stop VM
    stop_experiment_network(cfg_path, timeout=DEFAULT_SHUTDOWN_TIMEOUT, force=force)

    with vm.ProjectVMManager(cfg_path, mode=vm.MODE_EXPERIMENT) as manager:
        target_disk = Path(manager._get_target_disk_path())
        gold_disk = get_gold_disk_path(target_disk, manager.vm_name)
        storage_dir = Path(manager.storage_dir)

        # 2. Archive logs
        archived_path = None
        if archive:
            archived_path = archive_previous_run_logs(storage_dir, manager.vm_name, archive_dir=archive_dir)

        # 3. Revert overlay disk
        reverted_from_gold = False
        if gold_disk.is_file():
            shutil.copyfile(gold_disk, target_disk)
            reverted_from_gold = True
        elif target_disk.is_file():
            # If no gold snapshot exists, recreate fresh overlay from base
            target_disk.unlink()
            manager._create_disk_image()
        else:
            manager._create_disk_image()

        # 4. Offline image validation
        manager._validate_image(target_disk, overlay=True)

        return {
            "status": "reset",
            "vm_name": manager.vm_name,
            "target_disk": str(target_disk),
            "reverted_from_gold": reverted_from_gold,
            "gold_disk": str(gold_disk) if reverted_from_gold else None,
            "archived_logs": str(archived_path) if archived_path else None,
            "message": "Testbed reset to clean state successfully.",
        }


def get_experiment_network_status(config_path=None):
    """Retrieve complete status of the containment experiment network and VM."""
    cfg_path = config_path or preflight.DEFAULT_CONFIG_PATH
    with vm.ProjectVMManager(cfg_path, mode=vm.MODE_EXPERIMENT) as manager:
        status_info = manager.status()
        target_disk = Path(manager._get_target_disk_path())
        gold_disk = get_gold_disk_path(target_disk, manager.vm_name)
        topo_marker = target_disk.with_suffix(".topology")
        configured_topology = topo_marker.read_text(encoding="utf-8").strip() if topo_marker.is_file() else "flat"

        status_info["provisioned"] = gold_disk.is_file() or target_disk.with_suffix(".provisioned").is_file()
        status_info["gold_snapshot_exists"] = gold_disk.is_file()
        status_info["configured_topology"] = configured_topology
        return status_info

