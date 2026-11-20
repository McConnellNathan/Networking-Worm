"""replay.py: the researcher's entry point. observer.main is a double; nothing is served."""
import errno

import pytest

import replay


def serve_nothing(monkeypatch):
    seen = {}
    monkeypatch.setattr(replay.observer, "main", lambda argv: seen.update(argv=argv) or 0)
    return seen


def test_default_library_is_under_the_current_directory(tmp_path, monkeypatch):
    library = tmp_path / "experiments" / "library.sqlite"
    library.parent.mkdir()
    library.write_bytes(b"")
    monkeypatch.chdir(tmp_path)
    seen = serve_nothing(monkeypatch)
    assert replay.main([]) == 0
    assert seen["argv"][:2] == ["--db", str(library)]


def test_nothing_to_show_names_the_absolute_path_it_looked_for(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    serve_nothing(monkeypatch)
    assert replay.main(["--library", "elsewhere/library.sqlite"]) == 1
    err = capsys.readouterr().err
    assert "No experiments yet" in err and str(tmp_path / "elsewhere" / "library.sqlite") in err
    assert "make experiment" in err


def test_library_option_overrides_the_default_and_options_reach_the_observer(tmp_path, monkeypatch):
    library = tmp_path / "library.sqlite"
    library.write_bytes(b"")
    seen = serve_nothing(monkeypatch)
    assert replay.main(["--library", str(library), "--http-port", "7100", "--idle-exit", "0",
                        "--no-open-ui", "--output-dir", str(tmp_path / "out")]) == 0
    assert seen["argv"] == ["--db", str(library), "--report-port", "0", "--http-port", "7100",
                            "--idle-exit", "0", "--no-open-ui", "--output-dir", str(tmp_path / "out")]


def test_replay_takes_any_free_ports_by_default_and_exits_after_five_idle_minutes(tmp_path, monkeypatch):
    # A replay asks the OS for any free report and UI port (0) instead of 7000/7001,
    # so a forgotten replay, the observer or an editor port forward never blocks it.
    library = tmp_path / "library.sqlite"
    library.write_bytes(b"")
    monkeypatch.chdir(tmp_path)
    seen = serve_nothing(monkeypatch)
    assert replay.main(["--library", str(library)]) == 0
    assert seen["argv"] == ["--db", str(library), "--report-port", "0", "--http-port", "0",
                            "--idle-exit", "300", "--output-dir", str(tmp_path / "output")]


def busy_port(argv):
    raise OSError(errno.EADDRINUSE, "Address already in use")


def test_a_busy_ui_port_says_what_to_do_instead_of_a_traceback(tmp_path, monkeypatch, capsys):
    library = tmp_path / "library.sqlite"
    library.write_bytes(b"")
    monkeypatch.setattr(replay.observer, "main", busy_port)
    assert replay.main(["--library", str(library), "--http-port", "7001"]) == 1
    err = capsys.readouterr().err
    assert "Port 7001 is already in use" in err
    assert "without --http-port" in err


def test_other_os_errors_are_not_disguised_as_a_busy_port(tmp_path, monkeypatch):
    library = tmp_path / "library.sqlite"
    library.write_bytes(b"")

    def denied(argv):
        raise PermissionError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(replay.observer, "main", denied)
    with pytest.raises(PermissionError):
        replay.main(["--library", str(library)])


# --- The replay holds the library open, so clearing it is refused ---------------------

import experiment_library  # noqa: E402


def test_the_replay_holds_the_shared_library_lock_while_the_observer_runs(tmp_path, monkeypatch):
    experiments = tmp_path / "experiments"
    experiments.mkdir()
    (experiments / "library.sqlite").write_bytes(b"")
    seen = {}

    def observe(argv):
        seen["clear_refused"] = experiment_library.try_exclusive(experiments) is None
        return 0

    monkeypatch.setattr(replay.observer, "main", observe)
    assert replay.main(["--library", str(experiments / "library.sqlite")]) == 0
    assert seen["clear_refused"] is True
    with experiment_library.try_exclusive(experiments) as lock:
        assert lock is not None  # released once the observer returns


def test_a_replay_started_while_the_library_is_being_cleared_says_so(tmp_path, monkeypatch, capsys):
    experiments = tmp_path / "experiments"
    experiments.mkdir()
    (experiments / "library.sqlite").write_bytes(b"")
    serve_nothing(monkeypatch)
    with experiment_library.try_exclusive(experiments):
        assert replay.main(["--library", str(experiments / "library.sqlite")]) == 1
    assert "being cleared" in capsys.readouterr().err


# --- Analysis output: --output-dir reaches the observer --------------------------------


def test_the_output_dir_defaults_to_output_under_the_current_directory(tmp_path, monkeypatch):
    library = tmp_path / "experiments" / "library.sqlite"
    library.parent.mkdir()
    library.write_bytes(b"")
    monkeypatch.chdir(tmp_path)
    seen = serve_nothing(monkeypatch)
    assert replay.main([]) == 0
    assert seen["argv"][-2:] == ["--output-dir", str(tmp_path / "output")]


def test_a_relative_output_dir_is_made_absolute_before_it_reaches_the_observer(tmp_path, monkeypatch):
    library = tmp_path / "library.sqlite"
    library.write_bytes(b"")
    monkeypatch.chdir(tmp_path)
    seen = serve_nothing(monkeypatch)
    assert replay.main(["--library", str(library), "--output-dir", "figures"]) == 0
    assert seen["argv"][-2:] == ["--output-dir", str(tmp_path / "figures")]


def test_the_observer_serves_analysis_from_its_output_dir(tmp_path, monkeypatch):
    built = {}

    class Recorder:
        def __init__(self, **kwargs):
            built.update(kwargs)

        def start(self):
            raise KeyboardInterrupt  # stop before anything is served

        def close(self):
            pass

    monkeypatch.setattr(replay.observer, "ObserverService", Recorder)
    assert replay.observer.main(["--db", str(tmp_path / "lib.sqlite"), "--output-dir",
                                 str(tmp_path / "out"), "--no-open-ui"]) == 0
    assert built["output_root"] == tmp_path / "out"
