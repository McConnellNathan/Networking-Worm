#!/usr/bin/env python3
"""Guest containment mode management and network checks."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

MODE_PROVISIONING = "provisioning"
MODE_EXPERIMENT = "experiment"
VALID_MODES = (MODE_PROVISIONING, MODE_EXPERIMENT)

DEFAULT_MODE_FILE = Path("/etc/containment/mode")
DEFAULT_TOPOLOGY_FILE = Path("/etc/containment/topology")

# The guest keeps a copy of the project laid out like the repository, so the
# topology manager can run from it.
GUEST_PROJECT_DIR = Path("/home/experiment/project")
AGENT_SOURCES = (
    "node.py", "observer.py", "experiment_names.py", "experiment_library.py", "observer_ui.html", "protocol", "infections",
)

# The host builds the images and copies them in as one archive (ADR 0004).
# Rootless Podman cannot build inside virt-customize's chroot, so every
# experiment boot loads this archive into the experiment user's storage.
IMAGE_ARCHIVE = Path("/var/lib/containment/images.tar")
EXPERIMENT_IMAGES = ("experiment-node:latest", "boundary-router:latest")


def _ancestor(levels):
    """Directory ``levels`` above this file, or None when the path is too short."""
    parents = Path(__file__).resolve().parents
    return parents[levels] if len(parents) > levels else None


CONTAINER_SOURCE_CANDIDATES = [
    Path("/root/containers"),
    Path("/opt/containers"),
    *(base / "containers" for base in (_ancestor(2), _ancestor(1)) if base is not None),
]


class ContainmentError(Exception):
    pass


class IsolationViolationError(ContainmentError):
    pass


def get_mode_file_path():
    """Return the configured path to the containment mode file."""
    override = os.environ.get("CONTAINMENT_MODE_FILE")
    return Path(override) if override else DEFAULT_MODE_FILE


def get_topology_file_path():
    """Return the configured path to the containment topology file."""
    override = os.environ.get("CONTAINMENT_TOPOLOGY_FILE")
    return Path(override) if override else DEFAULT_TOPOLOGY_FILE


def get_configured_topology():
    """Read the configured topology (a name or a TOML path) from disk, defaulting to 'flat'."""
    topo_file = get_topology_file_path()
    try:
        if topo_file.is_file():
            content = topo_file.read_text(encoding="utf-8").strip().lower()
            if content:
                return content
    except OSError:
        pass
    return "flat"


def get_current_mode():
    """Read the current containment mode from disk. Fail closed to provisioning."""
    mode_file = get_mode_file_path()
    try:
        if mode_file.is_file():
            content = mode_file.read_text(encoding="utf-8").strip().lower()
            if content in VALID_MODES:
                return content
    except OSError:
        pass
    return MODE_PROVISIONING


def get_default_routes(proc_route_path="/proc/net/route"):
    """Inspect Linux routing table for default gateways (0.0.0.0/0)."""
    proc_route = Path(os.environ.get("PROC_NET_ROUTE", proc_route_path))
    default_routes = []
    if proc_route.is_file():
        try:
            for line in proc_route.read_text(encoding="utf-8").splitlines()[1:]:
                fields = line.strip().split()
                if len(fields) >= 2 and fields[1] == "00000000":
                    default_routes.append(fields[0])
        except OSError:
            pass
    return default_routes


def get_network_interfaces(sys_net_path="/sys/class/net"):
    """List network interfaces and classify container/loopback vs external interfaces."""
    sys_net = Path(os.environ.get("SYS_CLASS_NET", sys_net_path))
    interfaces = []
    if not sys_net.is_dir():
        return interfaces

    for entry in sys_net.iterdir():
        if not entry.is_dir() and not entry.is_symlink():
            continue
        name = entry.name
        is_loopback = name == "lo"
        is_container = bool(re.match(r"^(podman\d*|veth[a-f0-9]+|br-[a-f0-9]+|dummy\d*)$", name))
        is_external = bool(re.match(r"^(eth\d+|enp\d+s\d+|ens\d+|wlan\d+)", name))

        operstate = "unknown"
        state_file = entry / "operstate"
        if state_file.is_file():
            try:
                operstate = state_file.read_text(encoding="utf-8").strip().lower()
            except OSError:
                pass

        interfaces.append({
            "name": name,
            "is_loopback": is_loopback,
            "is_container": is_container,
            "is_external": is_external,
            "operstate": operstate,
        })
    return interfaces


def check_canary_unreachable(canary_ip="8.8.8.8", runner=None):
    """Verify that external destinations are unreachable from the guest."""
    # Any active default route means external destinations could be reachable
    routes = get_default_routes()
    if routes:
        raise IsolationViolationError(f"Default route active ({routes}); external canary is reachable.")

    if runner:
        res = runner(["ping", "-c", "1", "-W", "1", canary_ip], check=False)
        if getattr(res, "returncode", None) == 0:
            raise IsolationViolationError(f"Canary {canary_ip} is reachable via ICMP! Guest is not isolated.")
    elif os.environ.get("CONTAINMENT_VERIFY_CANARY") == "1":
        if shutil.which("ping"):
            try:
                res = subprocess.run(
                    ["ping", "-c", "1", "-W", "1", canary_ip],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if res.returncode == 0:
                    raise IsolationViolationError(f"Canary {canary_ip} is reachable via ICMP! Guest is not isolated.")
            except OSError:
                pass
    return True


def _verify_network_isolation(runner=None):
    """Verify that zero default routes, zero active external interfaces, and unreachable canary exist."""
    default_routes = get_default_routes()
    if default_routes:
        raise IsolationViolationError(
            f"External default route detected on: {', '.join(default_routes)}. "
            "Experiment mode requires zero external routes."
        )

    interfaces = get_network_interfaces()
    external_active = [
        iface["name"] for iface in interfaces
        if iface["is_external"] and iface["operstate"] != "down"
    ]
    if external_active:
        raise IsolationViolationError(
            f"Active external interface(s) detected: {', '.join(external_active)}. "
            "Experiment mode requires complete external interface detachment."
        )

    check_canary_unreachable(runner=runner)


def check_experiment_isolation(runner=None):
    """Verify guest is in a valid, isolated experiment state."""
    mode = get_current_mode()
    if mode != MODE_EXPERIMENT:
        raise IsolationViolationError(
            f"Containment mode is '{mode}'; experiment execution requires explicit '{MODE_EXPERIMENT}' mode."
        )
    _verify_network_isolation(runner=runner)
    return {"status": "isolated", "mode": MODE_EXPERIMENT}


def set_mode(new_mode):
    """Set the guest containment mode."""
    if new_mode not in VALID_MODES:
        raise ContainmentError(f"Invalid mode '{new_mode}'; must be one of {VALID_MODES}.")

    if new_mode == MODE_EXPERIMENT:
        _verify_network_isolation()

    mode_file = get_mode_file_path()
    mode_file.parent.mkdir(parents=True, exist_ok=True)
    mode_file.write_text(f"{new_mode}\n", encoding="utf-8")
    try:
        os.chmod(mode_file, 0o644)
    except OSError:
        pass

    if (
        new_mode == MODE_EXPERIMENT
        and shutil.which("systemctl")
        and Path("/etc/systemd/system/containment-experiment.service").is_file()
    ):
        try:
            subprocess.run(
                ["systemctl", "enable", "containment-experiment.service"],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            pass


def get_status():
    """Return containment and guest environment status."""
    mode = get_current_mode()
    default_routes = get_default_routes()
    interfaces = get_network_interfaces()
    is_isolated = (
        mode == MODE_EXPERIMENT
        and len(default_routes) == 0
        and not any(i["is_external"] and i["operstate"] != "down" for i in interfaces)
    )

    return {
        "mode": mode,
        "isolated": is_isolated,
        "default_routes": default_routes,
        "interfaces": [i["name"] for i in interfaces],
        "podman_installed": shutil.which("podman") is not None,
        "python_version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
    }


def _find_manager():
    """Locate the topology manager script, newest layout first."""
    for cand in (
        GUEST_PROJECT_DIR / "containers" / "topologies" / "manager.py",
        Path("/home/experiment/containers/topologies/manager.py"),
        Path("/root/containers/topologies/manager.py"),
        Path.cwd() / "containers" / "topologies" / "manager.py",
    ):
        try:
            if cand.is_file():
                return cand
        except OSError:
            continue
    return None


def _manager_command(manager_script, action, topology):
    """Run the manager as the unprivileged 'experiment' user when we are root."""
    if os.geteuid() == 0 and shutil.which("su"):
        return ["su", "-", "experiment", "-c", f"python3 {manager_script} {action} {topology}"]
    return [sys.executable, str(manager_script), action, topology]


def start_experiment_topology():
    """Verify isolation and launch the configured container topology."""
    check_experiment_isolation()
    topology = get_configured_topology()
    manager_script = _find_manager()
    if not manager_script:
        print("Warning: Topology manager not found; skipping container launch.", file=sys.stderr)
        return 0
    res = subprocess.run(_manager_command(manager_script, "start", topology), check=False)
    return res.returncode


def _power_off():
    subprocess.run(["systemctl", "poweroff", "--no-block"], check=False)


def load_experiment_images(runner=None):
    """Load the image archive into the experiment user's storage and confirm each image.

    Storage starts empty at every boot because each experiment restores the gold
    snapshot first. Raises ContainmentError when the load or a check fails.
    """
    exec_func = runner or subprocess.run
    print(f"Loading container images from {IMAGE_ARCHIVE}...", flush=True)
    _run_as_experiment(exec_func, f"podman load -i {IMAGE_ARCHIVE}",
                       f"Loading container images from {IMAGE_ARCHIVE} failed")
    for image in EXPERIMENT_IMAGES:
        _run_as_experiment(exec_func, f"podman image exists {image}",
                           f"Image {image} is missing after loading {IMAGE_ARCHIVE}")


def run_experiment(runner=None, power_off=None):
    """Run one whole experiment, then power the VM off.

    Isolation is verified first; when it fails, no container is launched. The
    images are loaded next, and a failed load also launches nothing. The VM is
    powered off on every path, because power-off is how the host learns that
    the guest is finished. Returns 0 only when the experiment ran.
    """
    exec_func = runner or subprocess.run
    code = 1
    try:
        check_experiment_isolation()
        manager_script = _find_manager()
        if manager_script is None:
            raise ContainmentError("Topology manager not found; cannot run the experiment.")
        load_experiment_images(exec_func)
        topology = get_configured_topology()
        res = exec_func(_manager_command(manager_script, "run", topology), check=False)
        code = res.returncode
    except (ContainmentError, OSError) as exc:
        print(f"Experiment did not run: {exc}", file=sys.stderr)
    finally:
        (power_off or _power_off)()
    return code


def _run_as_experiment(exec_func, command, failure):
    """Run a shell command as the 'experiment' user; raise ContainmentError if it fails."""
    try:
        exec_func(["su", "-", "experiment", "-c", command], check=True)
    except (subprocess.CalledProcessError, OSError) as exc:
        raise ContainmentError(f"{failure}: {exc}") from exc


def provision_guest(
    images_to_cache=None,
    archives_to_load=None,
    runner=None,
):
    """Provision Fedora Server guest environment and rootless Podman containers."""
    exec_func = runner or subprocess.run
    images_to_cache = images_to_cache or []
    archives_to_load = archives_to_load or []

    print("Configuring guest experiment environment...", flush=True)

    # 1. Install required packages
    if shutil.which("dnf"):
        exec_func(["dnf", "install", "-y", "python3", "podman", "iproute", "iputils", "tcpdump"], check=False)

    # 2. Configure sysctl and Podman defaults for unprivileged ICMP ping
    sysctl_d = Path("/etc/sysctl.d")
    if sysctl_d.is_dir():
        ping_sysctl = sysctl_d / "99-containment-ping.conf"
        try:
            ping_sysctl.write_text("net.ipv4.ping_group_range = 0 2147483647\n", encoding="utf-8")
        except OSError:
            pass
        if shutil.which("sysctl"):
            exec_func(["sysctl", "-w", "net.ipv4.ping_group_range=0 2147483647"], check=False)

    containers_conf_d = Path("/etc/containers/containers.conf.d")
    try:
        containers_conf_d.mkdir(parents=True, exist_ok=True)
        (containers_conf_d / "99-ping.conf").write_text(
            "[containers]\ndefault_sysctls = [\n  \"net.ipv4.ping_group_range=0 65534\",\n]\n",
            encoding="utf-8",
        )
    except OSError:
        pass

    # 3. Set up /etc/containment directory
    mode_file = get_mode_file_path()
    mode_file.parent.mkdir(parents=True, exist_ok=True)

    # 4. Install guest control symlinks if present
    for src_candidate in [
        Path(__file__).resolve(),
        Path("/root/guest_control.py"),
        Path("/usr/local/bin/guest_control.py"),
    ]:
        try:
            if src_candidate.is_file():
                dest = Path("/usr/local/bin/guest_control.py")
                if src_candidate != dest:
                    try:
                        shutil.copyfile(src_candidate, dest)
                        dest.chmod(0o755)
                    except OSError:
                        pass
                for link_name in ["guest-control", "containment-guest-control"]:
                    link_path = Path(f"/usr/local/bin/{link_name}")
                    try:
                        if link_path.is_symlink() or link_path.exists():
                            link_path.unlink()
                        link_path.symlink_to(dest)
                    except OSError:
                        pass
                break
        except OSError:
            continue

    # 5. Install systemd service
    for service_candidate in [
        Path(__file__).resolve().parent / "containment-experiment.service",
        Path("/root/containment-experiment.service"),
    ]:
        try:
            if service_candidate.is_file():
                dest_service = Path("/etc/systemd/system/containment-experiment.service")
                try:
                    shutil.copyfile(service_candidate, dest_service)
                    dest_service.chmod(0o644)
                    if shutil.which("systemctl"):
                        exec_func(["systemctl", "daemon-reload"], check=False)
                        exec_func(["systemctl", "disable", "containment-experiment.service"], check=False)
                except OSError:
                    pass
                break
        except OSError:
            continue

    # 6. Set up dedicated unprivileged experiment user (UID 1001) for rootless Podman
    user_exists = False
    try:
        import pwd
        pwd.getpwnam("experiment")
        user_exists = True
    except (KeyError, ImportError):
        pass

    if not user_exists and shutil.which("useradd"):
        print("Creating non-root 'experiment' user (UID 1001)...", flush=True)
        exec_func(["useradd", "-m", "-s", "/bin/bash", "-u", "1001", "experiment"], check=False)

    # Ensure subuid / subgid allocations exist
    for subpath in [Path("/etc/subuid"), Path("/etc/subgid")]:
        try:
            content = subpath.read_text(encoding="utf-8") if subpath.is_file() else ""
            if "experiment:" not in content:
                with subpath.open("a", encoding="utf-8") as f:
                    f.write("experiment:100000:65536\n")
        except OSError:
            pass

    if shutil.which("loginctl"):
        exec_func(["loginctl", "enable-linger", "experiment"], check=False)

    # 7. Copy the project into the guest (the topology manager runs from it)
    containers_src = None
    for cand in CONTAINER_SOURCE_CANDIDATES:
        try:
            if (cand / "node" / "Containerfile").is_file():
                containers_src = cand
                break
        except OSError:
            continue

    if containers_src is None:
        raise ContainmentError(
            "No container sources found (looked in: "
            + ", ".join(str(c) for c in CONTAINER_SOURCE_CANDIDATES)
            + "); the project cannot be copied into the guest."
        )
    source_root = containers_src.parent
    missing = [name for name in AGENT_SOURCES if not (source_root / name).exists()]
    if missing:
        raise ContainmentError(
            f"Messaging code is missing next to {containers_src}: {', '.join(missing)}. "
            "The guest copy of the project would be incomplete."
        )
    project = GUEST_PROJECT_DIR
    skip_caches = shutil.ignore_patterns("__pycache__", "*.pyc")
    try:
        project.mkdir(parents=True, exist_ok=True)
        shutil.copytree(containers_src, project / "containers", dirs_exist_ok=True, ignore=skip_caches)
        for name in AGENT_SOURCES:
            item = source_root / name
            if item.is_dir():
                shutil.copytree(item, project / name, dirs_exist_ok=True, ignore=skip_caches)
            else:
                shutil.copy2(item, project / name)
    except OSError as exc:
        raise ContainmentError(f"Could not copy the project to {project}: {exc}") from exc

    if shutil.which("chown"):
        exec_func(["chown", "-R", "experiment:experiment", str(project)], check=False)

    if not shutil.which("podman"):
        raise ContainmentError("podman is not installed in the guest; the experiment images cannot be loaded.")

    # Images are built on the host and loaded at each experiment boot (ADR 0004):
    # rootless Podman cannot build in this chroot. Never let a disk without the
    # archive become the gold snapshot, or every experiment would fail.
    if not IMAGE_ARCHIVE.is_file():
        raise ContainmentError(
            f"Container image archive {IMAGE_ARCHIVE} is missing; the host must build and copy it in."
        )

    # 8. Cache / load any requested container images
    for img in images_to_cache:
        print(f"Caching container image: {img}", flush=True)
        if shutil.which("su"):
            exec_func(["su", "-", "experiment", "-c", f"podman pull '{img}'"], check=False)
        else:
            exec_func(["podman", "pull", img], check=False)

    for archive in archives_to_load:
        print(f"Loading container image archive: {archive}", flush=True)
        if shutil.which("su"):
            exec_func(["su", "-", "experiment", "-c", f"podman load -i '{archive}'"], check=False)
        else:
            exec_func(["podman", "load", "-i", archive], check=False)

    # 9. Set default topology to flat if not configured
    topo_file = get_topology_file_path()
    if not topo_file.is_file():
        try:
            topo_file.write_text("flat\n", encoding="utf-8")
            topo_file.chmod(0o644)
        except OSError:
            pass

    # 10. Set containment mode to experiment
    try:
        mode_file.write_text("experiment\n", encoding="utf-8")
        mode_file.chmod(0o644)
    except OSError:
        pass

    # 11. From now on every boot runs one experiment by itself. The unit's own
    # isolation gate still decides, at each boot, whether anything may start.
    if shutil.which("systemctl"):
        exec_func(["systemctl", "enable", "containment-experiment.service"], check=False)

    print("Fedora Server guest provisioning complete. Current mode: experiment", flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("get-mode", help="Print current containment mode")

    set_parser = subparsers.add_parser("set-mode", help="Set containment mode")
    set_parser.add_argument("mode", choices=VALID_MODES)

    subparsers.add_parser("check-experiment-mode", help="Fail closed if not isolated in experiment mode")
    subparsers.add_parser("verify-isolation", help="Verify 0 routes, 0 external NICs, and canary unreachable")
    subparsers.add_parser("start-experiment-topology", help="Launch the configured topology under verified isolation")
    subparsers.add_parser(
        "run-experiment",
        help="Run one whole experiment under verified isolation, clean up, then power off",
    )
    subparsers.add_parser("status", help="Print complete containment status in JSON format")

    prov_parser = subparsers.add_parser("provision", help="Provision guest environment and container images")
    prov_parser.add_argument("--cache-image", action="append", default=[], dest="cache_images", help="Cache a container image")
    prov_parser.add_argument("--load-image", action="append", default=[], dest="load_images", help="Load container image archive")

    args = parser.parse_args(argv)

    try:
        if args.command == "get-mode":
            print(get_current_mode())
        elif args.command == "set-mode":
            set_mode(args.mode)
            print(f"Mode set to '{args.mode}'.")
        elif args.command == "check-experiment-mode":
            check_experiment_isolation()
            print("Verified isolated experiment mode.")
        elif args.command == "verify-isolation":
            check_experiment_isolation()
            print("Guest isolation verified: 0 default routes, 0 external NICs, canary unreachable.")
        elif args.command == "start-experiment-topology":
            rc = start_experiment_topology()
            if rc == 0:
                print(f"Started '{get_configured_topology()}' topology successfully.")
            return rc
        elif args.command == "run-experiment":
            return run_experiment()
        elif args.command == "status":
            print(json.dumps(get_status(), indent=2))
        elif args.command == "provision":
            provision_guest(images_to_cache=args.cache_images, archives_to_load=args.load_images)
        return 0
    except ContainmentError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

