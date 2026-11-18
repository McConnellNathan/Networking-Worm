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
                        "--no-open-ui"]) == 0
    assert seen["argv"] == ["--db", str(library), "--report-port", "0", "--http-port", "7100",
                            "--idle-exit", "0", "--no-open-ui"]


def test_replay_takes_any_free_ports_by_default_and_exits_after_five_idle_minutes(tmp_path, monkeypatch):
    # A replay asks the OS for any free report and UI port (0) instead of 7000/7001,
    # so a forgotten replay, the observer or an editor port forward never blocks it.
    library = tmp_path / "library.sqlite"
    library.write_bytes(b"")
    seen = serve_nothing(monkeypatch)
    assert replay.main(["--library", str(library)]) == 0
    assert seen["argv"] == ["--db", str(library), "--report-port", "0", "--http-port", "0",
                            "--idle-exit", "300"]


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
