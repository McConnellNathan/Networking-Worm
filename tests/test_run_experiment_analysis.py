"""After a successful sync, run_experiment writes each new experiment's analysis output.

The VM, isolation check and copy-out are mocked: nothing here touches libvirt.
A failed analysis is reported but never changes the experiment's exit code,
because the recorded history is already safe in the library.
"""
import pytest

from containment import run_experiment


@pytest.fixture
def mocked_vm(tmp_path, monkeypatch):
    """A whole unattended experiment with every host action replaced; returns the call log."""
    calls = []
    library = tmp_path / "experiments" / "library.sqlite"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(run_experiment.results, "require_tools", lambda: None)
    monkeypatch.setattr(run_experiment.manager, "load_topology",
                        lambda name: {"topology": {"duration": 1, "join_timeout": 1}})
    monkeypatch.setattr(run_experiment.orchestrator, "reset_experiment_network",
                        lambda **kwargs: {"target_disk": "disk.qcow2"})
    monkeypatch.setattr(run_experiment, "verify_isolation",
                        lambda **kwargs: {"overall_passed": True})
    monkeypatch.setattr(run_experiment.orchestrator, "start_experiment_network",
                        lambda **kwargs: calls.append("start"))
    monkeypatch.setattr(run_experiment.orchestrator, "wait_for_vm_off",
                        lambda config, timeout: True)

    def sync_results(experiments_dir, disk):
        calls.append("sync")
        return tmp_path / "runs" / "copy", tmp_path / "copy.sqlite", ["run-1", "run-2"], library

    monkeypatch.setattr(run_experiment, "sync_results", sync_results)
    monkeypatch.setattr(run_experiment, "report", lambda *synced: calls.append("report") or 0)
    return calls, library


def _generate_logging(calls, outcome=None):
    def generate(library, run_id, output_root=None, force=False):
        calls.append(("generate", library, run_id, output_root))
        if isinstance(outcome, Exception):
            raise outcome
        return output_root / f"folder-{run_id}"
    return generate


def test_each_new_experiment_is_analysed_after_the_sync(mocked_vm, tmp_path, monkeypatch, capsys):
    calls, library = mocked_vm
    monkeypatch.setattr(run_experiment.analysis, "generate", _generate_logging(calls))

    assert run_experiment.main(["--topology", "flat"]) == 0

    output_root = tmp_path / "output"
    assert calls == ["start", "sync", "report",
                     ("generate", library, "run-1", output_root),
                     ("generate", library, "run-2", output_root)]
    out = capsys.readouterr().out
    assert f"Analysis: {output_root / 'folder-run-1'}" in out
    assert f"Analysis: {output_root / 'folder-run-2'}" in out


@pytest.mark.parametrize("failure", [
    pytest.param("analysis", id="analysis-error"),
    pytest.param(RuntimeError("renderer crashed"), id="unexpected-error"),
])
def test_a_failed_analysis_is_reported_but_keeps_the_exit_code(mocked_vm, monkeypatch, capsys, failure):
    from analysis import AnalysisError

    calls, _ = mocked_vm
    error = AnalysisError("matplotlib is not installed") if failure == "analysis" else failure
    monkeypatch.setattr(run_experiment.analysis, "generate", _generate_logging(calls, error))

    assert run_experiment.main(["--topology", "flat"]) == 0

    assert [call[2] for call in calls if call[0] == "generate"] == ["run-1", "run-2"]
    err = capsys.readouterr().err
    assert "Analysis of experiment run-1 failed" in err and str(error) in err
    assert "python3 -m analysis run-1" in err
    # An unexpected error is a bug, so its traceback is shown; an AnalysisError is not one.
    assert ("Traceback" in err) == (failure != "analysis")


def test_a_sync_only_run_is_analysed_too(mocked_vm, tmp_path, monkeypatch):
    import json

    calls, library = mocked_vm
    monkeypatch.setattr(run_experiment.analysis, "generate", _generate_logging(calls))
    marker = tmp_path / "experiments" / run_experiment.UNSYNCED_MARKER
    marker.parent.mkdir(parents=True)
    marker.write_text(json.dumps({"disk": "disk.qcow2"}))

    assert run_experiment.main(["--sync-only"]) == 0

    assert calls[:2] == ["sync", "report"]
    assert [call[2] for call in calls[2:]] == ["run-1", "run-2"]
