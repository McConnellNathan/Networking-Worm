"""Host command sequencing. Every VM, libvirt and libguestfs call is a double."""
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from containment import run_experiment as cli
from containment.host import orchestrator, results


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
    monkeypatch.setattr(cli, "verify_isolation",
                        record("verify_isolation", lambda **k: {"overall_passed": state.isolated, "summary": ["nic found"]}))
    monkeypatch.setattr(orchestrator, "reset_experiment_network",
                        record("reset", {"target_disk": str(tmp_path / "vm.qcow2"), "vm_name": "vm"}))
    monkeypatch.setattr(orchestrator, "start_experiment_network", record("start", {"vm_name": "vm"}))
    monkeypatch.setattr(orchestrator, "wait_for_vm_off", record("wait", lambda *a, **k: state.vm_powered_off))
    monkeypatch.setattr(orchestrator, "stop_experiment_network", record("stop", {"status": "stopped"}))
    monkeypatch.setattr(results, "copy_out", record("copy_out", copy_out))
    monkeypatch.setattr(results, "merge_into_library", record("merge", lambda *a, **k: state.new_runs))
    monkeypatch.setattr(results, "summarize", lambda db, ids: [
        {"id": i, "status": "completed", "reason": "all_infected", "nodes": 4, "infected": 4} for i in ids])
    return state


def run(host, *extra):
    return cli.main(["--topology", "flat", "--experiments-dir", str(host.experiments), *extra])


def test_one_command_resets_verifies_starts_waits_and_syncs(host, capsys):
    assert run(host) == 0
    assert host.calls == ["require_tools", "reset", "verify_isolation", "start", "wait", "copy_out", "merge"]
    assert not (host.experiments / cli.UNSYNCED_MARKER).exists()
    out = capsys.readouterr().out
    assert "run-1" in out and "all_infected" in out and "make replays" in out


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


def test_unknown_topology_is_rejected_before_the_vm_is_touched(host):
    with pytest.raises(SystemExit):
        run(host, "--topology", "nope")
    assert host.calls == []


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


def test_start_failure_keeps_nothing_marked_unsynced(host, monkeypatch):
    def failing(*args, **kwargs):
        host.calls.append("start")
        raise orchestrator.OrchestrationError("libvirt said no")
    monkeypatch.setattr(orchestrator, "start_experiment_network", failing)
    assert run(host) != 0
    assert "wait" not in host.calls and "copy_out" not in host.calls
    assert not (host.experiments / cli.UNSYNCED_MARKER).exists()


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


# --- replays and Makefile ------------------------------------------------------

def test_replays_opens_the_library_in_the_existing_observer(tmp_path, monkeypatch):
    import replays
    library = tmp_path / "library.sqlite"
    library.write_bytes(b"")
    seen = {}
    monkeypatch.setattr(replays.observer, "main", lambda argv: seen.update(argv=argv) or 0)
    assert replays.main(["--library", str(library), "--no-open-ui"]) == 0
    assert seen["argv"][:2] == ["--db", str(library)] and "--no-open-ui" in seen["argv"]


def test_replays_explains_when_there_is_nothing_to_show(tmp_path, capsys):
    import replays
    assert replays.main(["--library", str(tmp_path / "library.sqlite")]) == 1
    assert "make experiment" in capsys.readouterr().err
    assert not (tmp_path / "library.sqlite").exists()


def test_makefile_is_a_thin_wrapper():
    text = (Path(__file__).resolve().parents[1] / "Makefile").read_text()
    assert "containment/run_experiment.py --topology $(TOPOLOGY)" in text
    assert "replays.py" in text and "TOPOLOGY ?= flat" in text
    assert "pytest" in text
