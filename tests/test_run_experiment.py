"""Host command sequencing. Every VM, libvirt and libguestfs call is a double."""
import io
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from containers.topologies import manager, picker, wizard
from containment import run_experiment as cli
from containment.host import orchestrator, preflight, results

TOPOLOGIES_DIR = Path(__file__).resolve().parents[1] / "containers" / "topologies"


@pytest.fixture
def host(tmp_path, monkeypatch):
    """Record the order of every host action; nothing real is started."""
    calls = []
    state = MagicMock()
    state.calls = calls
    state.experiments = tmp_path / "experiments"
    state.vm_powered_off = True
    state.isolated = True
    state.new_runs = ["run-1"]

    def record(name, value=None):
        def action(*args, **kwargs):
            calls.append(name)
            return value(*args, **kwargs) if callable(value) else value
        return action

    def copy_out(disk, dest, **kwargs):
        dest.mkdir(parents=True)
        return dest / "experiments.sqlite"

    monkeypatch.setattr(results, "require_tools", record("require_tools"))
    state.apply_guestfs_env = MagicMock()
    monkeypatch.setattr(preflight, "apply_guestfs_env", state.apply_guestfs_env)
    monkeypatch.setattr(cli, "verify_isolation",
                        record("verify_isolation", lambda **k: {"overall_passed": state.isolated, "summary": ["nic found"]}))
    monkeypatch.setattr(orchestrator, "reset_experiment_network",
                        record("reset", {"target_disk": str(tmp_path / "vm.qcow2"), "vm_name": "vm"}))
    monkeypatch.setattr(orchestrator, "start_experiment_network", record("start", {"vm_name": "vm"}))
    monkeypatch.setattr(orchestrator, "wait_for_vm_off", record("wait", lambda *a, **k: state.vm_powered_off))
    monkeypatch.setattr(orchestrator, "stop_experiment_network", record("stop", {"status": "stopped"}))
    def copy_logs(disk, dest, **kwargs):
        if state.logs is None:
            raise results.ResultsError("Could not copy the container logs out: disk is locked")
        logs = dest / results.LOGS_NAME
        logs.mkdir()
        for name, text in state.logs.items():
            (logs / name).write_text(text)
        return logs

    state.logs = {"observer.log": "join timeout\n"}
    monkeypatch.setattr(results, "copy_out", record("copy_out", copy_out))
    monkeypatch.setattr(results, "copy_logs", record("copy_logs", copy_logs))
    monkeypatch.setattr(results, "merge_into_library", record("merge", lambda *a, **k: state.new_runs))
    monkeypatch.setattr(results, "summarize", lambda db, ids: [
        {"id": i, "status": "completed", "reason": "all_infected", "nodes": 4, "infected": 4,
         "infections": [{"node": "a", "by": None}, {"node": "b", "by": "a"}]} for i in ids])
    return state


def run(host, *extra):
    return cli.main(["--topology", "flat", "--experiments-dir", str(host.experiments), *extra])


def test_one_command_resets_verifies_starts_waits_and_syncs(host, capsys):
    assert run(host) == 0
    assert host.calls == ["require_tools", "reset", "verify_isolation", "start", "wait", "copy_out", "merge"]
    assert not (host.experiments / cli.UNSYNCED_MARKER).exists()
    out = capsys.readouterr().out
    assert "run-1" in out and "all_infected" in out
    assert "a (initially infected)" in out and "a -> b" in out
    library = host.experiments / cli.LIBRARY_NAME
    replay_script = Path(__file__).resolve().parents[1] / "replay.py"
    assert f"View:     python3 {replay_script} --library {library}" in out


def test_libguestfs_kernel_env_is_applied_once_per_run(host):
    assert run(host) == 0
    host.apply_guestfs_env.assert_called_once_with()


def test_sync_only_also_applies_the_libguestfs_kernel_env(host):
    assert run(host, "--sync-only") == 0  # nothing to sync, but copy_out would need it
    host.apply_guestfs_env.assert_called_once_with()


def test_wait_limit_covers_join_timeout_duration_and_boot_margin(host, monkeypatch):
    seen = {}
    monkeypatch.setattr(orchestrator, "wait_for_vm_off",
                        lambda config, timeout: seen.update(timeout=timeout) or True)
    assert run(host, "--boot-margin", "100") == 0
    assert seen["timeout"] == 60 + 60 + 100  # flat: join_timeout 60 + duration 60


def test_missing_host_tools_stop_everything_before_the_vm_is_touched(host, monkeypatch, capsys):
    def missing():
        host.calls.append("require_tools")
        raise results.ResultsError("libguestfs tools are missing")
    monkeypatch.setattr(results, "require_tools", missing)
    assert run(host) != 0
    assert host.calls == ["require_tools"]
    assert "libguestfs" in capsys.readouterr().err


def test_failed_isolation_verification_never_starts_the_vm(host, capsys):
    host.isolated = False
    assert run(host) == 3
    assert "start" not in host.calls and "wait" not in host.calls
    assert not (host.experiments / cli.UNSYNCED_MARKER).exists()


def test_unknown_topology_is_rejected_before_the_vm_is_touched(host, capsys):
    assert run(host, "--topology", "nope") != 0
    assert "reset" not in host.calls and "start" not in host.calls
    assert "nope" in capsys.readouterr().err


# --- choosing a topology -------------------------------------------------------

class FakeStdin(io.StringIO):
    """Scripted standard input that claims, or denies, being a terminal."""

    def __init__(self, text, tty):
        super().__init__(text)
        self.tty = tty

    def isatty(self):
        return self.tty


def run_without_topology(host, monkeypatch, text="", tty=True):
    monkeypatch.setattr("sys.stdin", FakeStdin(text, tty))
    return cli.main(["--experiments-dir", str(host.experiments)])


def started_topology(host, monkeypatch):
    seen = {}
    monkeypatch.setattr(orchestrator, "start_experiment_network",
                        lambda **kwargs: host.calls.append("start") or seen.update(kwargs) or {"vm_name": "vm"})
    return seen


def menu_names():
    """The topologies the picker numbers: valid ones only, in discovery order."""
    return [entry.name for entry in manager.discover_topologies()[0]]


def test_without_topology_a_terminal_is_prompted_and_the_chosen_number_runs(host, monkeypatch, capsys):
    seen = started_topology(host, monkeypatch)
    number = 1 + menu_names().index("segmented")
    assert run_without_topology(host, monkeypatch, f"{number}\n") == 0
    assert seen["topology"] == "segmented"
    out = capsys.readouterr().out
    assert f"{number}) segmented" in out and "flat — Baseline" in out


def test_invalid_answers_re_prompt_before_anything_is_reset(host, monkeypatch, capsys):
    seen = started_topology(host, monkeypatch)
    flat = 1 + menu_names().index("flat")
    assert run_without_topology(host, monkeypatch, f"banana\n99\n{flat}\n") == 0
    assert seen["topology"] == "flat"
    assert capsys.readouterr().out.count("Enter a number from 1 to") == 2


def test_ending_input_at_the_prompt_touches_nothing(host, monkeypatch):
    assert run_without_topology(host, monkeypatch, "") != 0
    assert host.calls == ["require_tools"]


def test_a_terminal_can_create_a_new_topology_and_its_name_is_chosen(monkeypatch, capsys):
    entries = [
        manager.TopologyEntry("flat", "Baseline", Path("/t/flat/topology.toml")),
        manager.TopologyEntry("star", "Hub", Path("/t/star/topology.toml")),
    ]
    monkeypatch.setattr(manager, "discover_topologies", lambda: (entries, []))
    monkeypatch.setattr(wizard, "run_wizard", lambda: "made-by-wizard")
    monkeypatch.setattr("sys.stdin", FakeStdin("3\n", tty=True))
    assert cli.choose_topology() == "made-by-wizard"
    menu = [line for line in capsys.readouterr().out.splitlines() if line.startswith("  ")]
    assert menu[-1] == "  3) Create a new topology"


def test_a_cancelled_wizard_chooses_nothing(monkeypatch, capsys):
    def cancel():
        raise picker.NoTopologyChosen("The topology wizard was cancelled; nothing was written.")

    monkeypatch.setattr(manager, "discover_topologies", lambda: ([], []))
    monkeypatch.setattr(wizard, "run_wizard", cancel)
    monkeypatch.setattr("sys.stdin", FakeStdin("1\n", tty=True))
    assert cli.choose_topology() is None
    assert "cancelled" in capsys.readouterr().err


def test_without_topology_and_no_terminal_it_fails_listing_the_choices(host, monkeypatch, capsys):
    assert run_without_topology(host, monkeypatch, "1\n", tty=False) != 0
    assert host.calls == ["require_tools"]
    err = capsys.readouterr().err
    assert "segmented — " in err and "flat — Baseline" in err
    assert "--topology" in err and "TOPOLOGY=" in err


def test_sync_only_never_asks_for_a_topology(host, monkeypatch):
    host.experiments.mkdir()
    (host.experiments / cli.UNSYNCED_MARKER).write_text(json.dumps({"disk": "/vm.qcow2"}))
    monkeypatch.setattr("sys.stdin", FakeStdin("", tty=False))
    assert cli.main(["--sync-only", "--experiments-dir", str(host.experiments)]) == 0


def test_topology_may_be_a_path_to_a_toml_file(host, monkeypatch, tmp_path):
    seen = started_topology(host, monkeypatch)
    custom = tmp_path / "mine.toml"
    custom.write_bytes((TOPOLOGIES_DIR / "flat" / "topology.toml").read_bytes())
    assert run(host, "--topology", str(custom)) == 0
    assert seen["topology"] == str(custom)


def test_refuses_to_reset_while_the_previous_experiment_is_unsynced(host, capsys):
    host.experiments.mkdir()
    marker = host.experiments / cli.UNSYNCED_MARKER
    marker.write_text(json.dumps({"disk": "/vm.qcow2", "topology": "flat"}))
    assert run(host) != 0
    assert "reset" not in host.calls and "start" not in host.calls
    err = capsys.readouterr().err
    assert "--sync-only" in err and "--discard-unsynced" in err
    assert marker.exists()


def test_discard_unsynced_allows_the_reset(host):
    host.experiments.mkdir()
    (host.experiments / cli.UNSYNCED_MARKER).write_text(json.dumps({"disk": "/vm.qcow2"}))
    assert run(host, "--discard-unsynced") == 0
    assert "reset" in host.calls and "merge" in host.calls


def test_sync_only_copies_the_previous_experiment_without_touching_the_vm(host):
    host.experiments.mkdir()
    marker = host.experiments / cli.UNSYNCED_MARKER
    marker.write_text(json.dumps({"disk": "/vm.qcow2", "topology": "flat"}))
    assert run(host, "--sync-only") == 0
    assert host.calls == ["require_tools", "copy_out", "merge"]
    assert not marker.exists()


def test_marker_survives_when_the_copy_fails_so_results_are_not_lost(host, monkeypatch, capsys):
    def failing(*args, **kwargs):
        raise results.ResultsError("disk is busy")
    monkeypatch.setattr(results, "copy_out", failing)
    assert run(host) != 0
    marker = host.experiments / cli.UNSYNCED_MARKER
    assert json.loads(marker.read_text())["disk"].endswith("vm.qcow2")
    assert "disk is busy" in capsys.readouterr().err


def test_vm_that_never_powers_off_is_stopped_then_synced_and_reported_as_failure(host, capsys):
    host.vm_powered_off = False
    assert run(host) != 0
    assert host.calls == ["require_tools", "reset", "verify_isolation", "start", "wait", "stop", "copy_out", "merge"]
    assert "did not power off" in capsys.readouterr().err


def test_no_recorded_experiment_is_a_failure(host, capsys):
    host.new_runs = []
    assert run(host) != 0
    assert "No experiment was recorded" in capsys.readouterr().err


def test_no_recorded_experiment_points_at_the_logs_and_names_missing_ones(host, capsys):
    host.new_runs = []
    host.logs = {"observer.log": "join timeout\n", "r1.log": "ok\n",
                 results.MISSING_LOGS: "a: Error: no container with name or ID \"a\" found\n"}
    assert run(host) != 0
    assert host.calls[-2:] == ["merge", "copy_logs"]
    out, err = capsys.readouterr()
    (folder,) = (host.experiments / "runs").glob("2*")
    assert f"Logs:     {folder / results.LOGS_NAME}" in out + err
    assert 'No log for a: Error: no container with name or ID "a" found' in err


def test_a_recorded_experiment_leaves_the_results_folder_without_logs(host):
    assert run(host) == 0
    assert "copy_logs" not in host.calls
    (folder,) = (host.experiments / "runs").glob("2*")
    assert not (folder / results.LOGS_NAME).exists()


def test_logs_that_cannot_be_copied_are_a_warning_not_a_new_failure(host, capsys):
    host.new_runs, host.logs = [], None
    assert run(host) == 1
    err = capsys.readouterr().err
    assert "No experiment was recorded" in err and "disk is locked" in err
    assert not (host.experiments / cli.UNSYNCED_MARKER).exists()


def test_start_failure_keeps_nothing_marked_unsynced(host, monkeypatch):
    def failing(*args, **kwargs):
        host.calls.append("start")
        raise orchestrator.OrchestrationError("libvirt said no")
    monkeypatch.setattr(orchestrator, "start_experiment_network", failing)
    assert run(host) != 0
    assert "wait" not in host.calls and "copy_out" not in host.calls
    assert not (host.experiments / cli.UNSYNCED_MARKER).exists()


# --- experiments directory ----------------------------------------------------

def test_experiments_dir_defaults_to_the_current_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert cli.parse([]).experiments_dir == tmp_path / "experiments"


def test_experiments_dir_option_overrides_the_default(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert cli.parse(["--experiments-dir", "/data/x"]).experiments_dir == Path("/data/x")


def test_relative_experiments_dir_is_made_absolute(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert cli.parse(["--experiments-dir", "data"]).experiments_dir == tmp_path / "data"


def test_a_run_without_experiments_dir_writes_results_under_the_current_directory(host, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    seen = {}
    monkeypatch.setattr(results, "merge_into_library",
                        lambda database, library, output_root: seen.update(
                            library=library, output_root=output_root) or ["run-1"])
    assert cli.main(["--topology", "flat"]) == 0
    assert seen["library"] == tmp_path / "experiments" / cli.LIBRARY_NAME
    assert seen["output_root"] == tmp_path / "output"
    assert f"Results:  {tmp_path / 'experiments' / 'runs'}" in capsys.readouterr().out


def test_isolation_report_is_saved_with_the_results(host, monkeypatch):
    seen = {}
    monkeypatch.setattr(cli, "verify_isolation",
                        lambda **kwargs: seen.update(kwargs) or {"overall_passed": True, "summary": []})
    assert run(host) == 0
    assert seen["save_report"] is True
    report_path = Path(seen["output_path"])
    assert report_path.parent == host.experiments / "runs"
    assert report_path.name.startswith("isolation_report_") and report_path.suffix == ".json"

# --- orchestrator: wait for power-off ----------------------------------------

def fake_manager(active_states):
    domain = MagicMock()
    domain.isActive.side_effect = active_states
    manager = MagicMock()
    manager.__enter__.return_value = manager
    manager.get_domain.return_value = domain
    return manager


def test_wait_for_vm_off_returns_true_when_the_guest_powers_off():
    manager = fake_manager([1, 1, 0])
    with patch.object(orchestrator.vm, "ProjectVMManager", return_value=manager):
        assert orchestrator.wait_for_vm_off("cfg", timeout=100, poll_interval=0, sleep=lambda s: None) is True


def test_wait_for_vm_off_returns_false_at_the_limit_without_stopping_anything():
    manager = fake_manager([1] * 50)
    ticks = iter(range(0, 500, 10))
    with patch.object(orchestrator.vm, "ProjectVMManager", return_value=manager):
        assert orchestrator.wait_for_vm_off("cfg", timeout=30, poll_interval=1,
                                            sleep=lambda s: None, clock=lambda: next(ticks)) is False
    manager.stop_vm.assert_not_called()


# --- Makefile ------------------------------------------------------------------

def test_makefile_is_a_thin_wrapper():
    text = (Path(__file__).resolve().parents[1] / "Makefile").read_text()
    assert "containment/run_experiment.py $(if $(TOPOLOGY),--topology '$(TOPOLOGY)')" in text
    assert "$(PYTHON) replay.py" in text and "replays.py" not in text
    assert "TOPOLOGY ?=" not in text  # unset means: prompt for one
    assert "pytest" in text


def test_experiment_that_never_started_clears_the_unsynced_marker(host, monkeypatch, capsys):
    def never_started(*args, **kwargs):
        raise results.ExperimentNeverStarted("The experiment never started in the VM")
    monkeypatch.setattr(results, "copy_out", never_started)
    assert run(host) == 1
    assert not (host.experiments / cli.UNSYNCED_MARKER).exists()
    assert "never started" in capsys.readouterr().err
