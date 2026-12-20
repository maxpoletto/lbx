import io
import sys

import pytest

from conftest import connect_to_test_server, photo
from lbx.cli import main
from lbx.util import read_json, write_json


@pytest.fixture
def batch(library):
    root, _, _ = library
    for name in ("Rigi", "Winter hike"):
        photo(root / name / "pic.jpg")
        write_json(root / name / "manifest.json", {"visibility": "private", "access": ["inner"], "title": name})
    return root, ["--root", str(root), "access"]


def test_preview_apply_and_remove_multiple_albums(batch, capsys):
    root, access = batch
    rigi = root / "Rigi/manifest.json"
    old = rigi.read_bytes()
    grant = [*access, "grant", "outer", "Rigi", "Winter hike", "Rigi"]
    assert main(grant) == 0
    preview = capsys.readouterr()
    assert not preview.out and "--apply" in preview.err and "Winter hike" in preview.err
    assert rigi.read_bytes() == old
    assert main([*grant, "--apply"]) == 0
    assert read_json(rigi) == {"visibility": "private", "access": ["inner", "outer"], "title": "Rigi"}
    modified = rigi.stat().st_mtime_ns
    assert main([*grant, "--apply"]) == 0
    assert rigi.stat().st_mtime_ns == modified
    assert main([*access, "remove", "outer", "Rigi", "Winter hike", "--apply"]) == 0
    assert rigi.read_bytes() == old
    assert read_json(root / "Winter hike/manifest.json")["access"] == ["inner"]
    assert not (root / ".lbx/hash-cache.json").exists()


@pytest.mark.parametrize("bad", ["bad", "../master/Rigi", "/outside", "north", "private", "trips/norway"])
def test_invalid_target_prevents_every_write(batch, bad):
    root, access = batch
    assert main([*access, "grant", "outer", "Rigi", bad, "--apply"]) == 1
    assert read_json(root / "Rigi/manifest.json")["access"] == ["inner"]


def test_never_widen_parents_or_empty_a_private_group(batch, capsys):
    root, access = batch
    assert main([*access, "create", "friends"]) == 0
    assert main([*access, "grant", "friends", "private/family", "--apply"]) == 1
    assert "blocked by private" in capsys.readouterr().err
    assert main([*access, "remove", "inner", "Rigi", "--apply"]) == 1
    assert main([*access, "grant", "outer", "private/family", "--apply"]) == 0
    assert read_json(root / "private/manifest.json")["access"] == ["outer"]
    assert main([*access, "show", "outer", "--paths"]) == 0
    assert "private/family" in capsys.readouterr().out
    write_json(root / "private/manifest.json", {"enabled": False})
    assert main([*access, "grant", "friends", "private/family", "--apply"]) == 1
    assert main([*access, "revoke", "friends", "--apply"]) == 0
    assert main([*access, "grant", "friends", "Rigi", "--apply"]) == 1


def test_piped_absolute_and_relative_paths_require_complete_records(batch, monkeypatch):
    root, access = batch
    pipe = [*access, "grant", "outer", "--from0", "--apply"]
    monkeypatch.setattr(sys, "stdin", io.StringIO("Rigi\0Winter"))
    assert main(pipe) == 1
    assert read_json(root / "Rigi/manifest.json")["access"] == ["inner"]
    monkeypatch.setattr(sys, "stdin", io.StringIO("Rigi\0" + str(root / "Winter hike") + "\0"))
    assert main(pipe) == 0
    assert read_json(root / "Winter hike/manifest.json")["access"] == ["inner", "outer"]


def test_grants_stay_local_until_sync_and_remote_edits_are_rejected(batch, deployed, monkeypatch):
    root, access = batch
    app, _, _ = deployed
    calls = connect_to_test_server(monkeypatch, app)
    for action in ("grant", "remove"):
        assert main(["--server", "photos.example", "access", action, "outer", "Rigi", "--apply"]) == 1
    assert main([*access, "grant", "outer", "Rigi", "--apply"]) == 0
    assert not calls
    assert main(["sync", str(root)]) == 0
    assert "sync/commit" in calls


def test_concurrent_change_during_review_cancels_batch(batch, monkeypatch):
    root, access = batch
    monkeypatch.setattr("lbx.sharing.interactive", lambda: True)
    monkeypatch.setattr("lbx.sharing.choose_albums", lambda choices: ["Rigi", "Winter hike"])

    def confirm(*args):
        write_json(root / "Winter hike/manifest.json", {"title": "changed elsewhere"})
        return "yes"

    monkeypatch.setattr("lbx.sharing.ask", confirm)
    assert main([*access, "grant", "outer"]) == 1
    assert read_json(root / "Rigi/manifest.json")["access"] == ["inner"]
    assert read_json(root / "Winter hike/manifest.json") == {"title": "changed elsewhere"}


def test_interruption_reports_progress_and_can_be_retried(batch, monkeypatch, capsys):
    root, access = batch
    args = [*access, "grant", "outer", "Rigi", "Winter hike", "--apply"]

    def interrupt(path, *args, **kwargs):
        if "Winter hike" in path.parts:
            raise KeyboardInterrupt
        write_json(path, *args, **kwargs)

    with monkeypatch.context() as context:
        context.setattr("lbx.grants.write_json", interrupt)
        assert main(args) == 1
    error = capsys.readouterr().err
    assert "Saved: Rigi" in error and "Pending: Winter hike" in error
    assert main(args) == 0
    assert read_json(root / "Rigi/manifest.json")["access"] == ["inner", "outer"]
    assert read_json(root / "Winter hike/manifest.json")["access"] == ["inner", "outer"]


def test_terminal_picker_keeps_selection_while_filtering():
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    from lbx.picker import choose_albums

    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        pipe.send_text("hike \x15ri \r")
        assert choose_albums(["Rigi", "Winter hike", "Other"]) == ["Rigi", "Winter hike"]
        pipe.send_text("\t \x1b[A \r")
        assert choose_albums(["Rigi", "Other"]) == ["Other", "Rigi"]
        pipe.send_text("\x03")
        with pytest.raises(KeyboardInterrupt):
            choose_albums(["Rigi"])


def test_guided_grant_and_declined_removal(batch, monkeypatch):
    root, access = batch
    monkeypatch.setattr("lbx.sharing.interactive", lambda: True)
    monkeypatch.setattr("lbx.sharing.choose_albums", lambda choices: ["Rigi"])
    answers = iter(["grant", "outer", "y", "remove", "outer", "n"])
    monkeypatch.setattr("lbx.sharing.ask", lambda *args, **kwargs: next(answers))
    assert main(access) == 0
    assert main(access) == 0
    assert read_json(root / "Rigi/manifest.json")["access"] == ["inner", "outer"]
