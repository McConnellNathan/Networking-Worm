"""replay.py: the researcher's entry point. observer.main is a double; nothing is served."""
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
    assert replay.main(["--library", str(library), "--http-port", "7100", "--no-open-ui"]) == 0
    assert seen["argv"] == ["--db", str(library), "--http-port", "7100", "--no-open-ui"]
