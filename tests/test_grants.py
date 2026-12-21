import io
import sys
import unicodedata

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


@pytest.mark.parametrize("bad", ["bad", "../master/Rigi", "/outside", "north", "private", "trips/norway/fjord.jpg"])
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
    monkeypatch.setattr("lbx.sharing.choose_albums", lambda *args: ["Rigi", "Winter hike"])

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


def test_terminal_picker_keeps_selection_while_filtering(batch, library):
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    from lbx.access import Access
    from lbx.library import inventory
    from lbx.picker import choose_albums

    root, _ = batch
    owner = library[2]
    access = Access(inventory(root, owner).nodes, owner["access"])

    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        pipe.send_text("hike \x15ri \r")
        assert choose_albums(access, "grant", "outer") == ["Rigi", "Winter hike"]
        pipe.send_text("\t \x1b[A \r")
        assert choose_albums(access, "grant", "outer") == ["Rigi", "Winter hike"]
        pipe.send_text("\x03")
        with pytest.raises(KeyboardInterrupt):
            choose_albums(access, "grant", "outer")


def test_guided_grant_and_declined_removal(batch, monkeypatch):
    root, access = batch
    monkeypatch.setattr("lbx.sharing.interactive", lambda: True)
    monkeypatch.setattr("lbx.sharing.choose_albums", lambda *args: ["Rigi"])
    answers = iter(["grant", "outer", "y", "remove", "outer", "n"])
    monkeypatch.setattr("lbx.sharing.ask", lambda *args, **kwargs: next(answers))
    assert main(access) == 0
    assert main(access) == 0
    assert read_json(root / "Rigi/manifest.json")["access"] == ["inner", "outer"]


def test_shell_paths_use_the_spelling_from_inventory(batch, monkeypatch, capsys):
    root, access = batch
    monkeypatch.chdir(root.parent)
    monkeypatch.setenv("HOME", str(root.parent))
    names = ["20260730-chli-windgällen", "20260912-bös-fulen", "20260925-hausstock"]
    albums = [root / "2026" / unicodedata.normalize("NFD", name) for name in names]
    for album in albums:
        photo(album / "photo.jpg")
        write_json(album / "manifest.json", {"visibility": "private", "access": ["inner"]})
    args = [
        str(root / "2026" / names[0]) + "/",
        "./master/2026/" + names[1],
        "~/master/2026/" + names[2],
        "2026/" + names[0],
    ]
    assert main([*access, "grant", "outer", *args, "--apply"]) == 0
    assert "Saved 3 albums" in capsys.readouterr().err
    assert len(list((root / "2026").iterdir())) == 3
    for album in albums:
        assert read_json(album / "manifest.json")["access"] == ["inner", "outer"]
    monkeypatch.chdir(albums[-1])
    assert main([*access, "remove", "outer", "../" + names[0], "--apply"]) == 0
    assert read_json(albums[0] / "manifest.json")["access"] == ["inner"]


def test_piped_paths_and_master_prefix_match_normalized_unicode(batch, monkeypatch):
    root, _ = batch
    monkeypatch.setenv("LBX_CREDENTIALS", str(root.with_suffix(".owner.json")))
    root = root.rename(root.with_name("bös"))
    directory = root / "2026/Bergüner Stöcke"
    photo(directory / "photo.jpg")
    write_json(directory / "manifest.json", {"visibility": "private", "access": ["inner"]})
    path = unicodedata.normalize("NFD", str(directory))
    monkeypatch.setattr(sys, "stdin", io.StringIO(path + "/\0"))
    assert main(["--root", str(root), "access", "grant", "outer", "--from0", "--apply"]) == 0
    assert read_json(directory / "manifest.json")["access"] == ["inner", "outer"]


def test_non_unique_album_spelling_is_rejected_as_a_batch(batch, capsys):
    root, access = batch
    full = "Bös Fülen"
    names = [full, unicodedata.normalize("NFD", full)]
    for name in names:
        directory = root / name
        if directory.exists():
            pytest.skip("Filesystem coalesces Unicode variants")
        write_json(directory / "manifest.json", {"visibility": "private", "access": ["inner"]})
    assert main([*access, "grant", "outer", "Rigi", "Bo\u0308s Fülen", "--apply"]) == 1
    assert "ambiguous" in capsys.readouterr().err.lower()
    assert read_json(root / "Rigi/manifest.json")["access"] == ["inner"]


def test_outside_paths_cannot_select_a_matching_suffix(batch, monkeypatch):
    root, access = batch
    outside = root.with_name("master-copy") / "Rigi"
    outside.mkdir(parents=True)
    monkeypatch.chdir(root.parent)
    for path in (str(outside), "./master-copy/Rigi", str(root / "../master-copy/Rigi")):
        assert main([*access, "grant", "outer", path, "--apply"]) == 1
    assert read_json(root / "Rigi/manifest.json")["access"] == ["inner"]


def test_relative_path_ambiguous_between_master_and_cwd(batch, monkeypatch, capsys):
    root, access = batch
    write_json(root / "2026/Rigi/manifest.json", {"visibility": "private", "access": ["inner"]})
    monkeypatch.chdir(root / "2026")
    assert main([*access, "grant", "outer", "Rigi", "--apply"]) == 1
    assert "ambiguous" in capsys.readouterr().err
    for album in ("Rigi", "2026/Rigi"):
        assert read_json(root / album / "manifest.json")["access"] == ["inner"]


def test_grant_makes_public_albums_private_in_one_reviewed_batch(batch, capsys):
    root, access = batch
    bare = root / "2026/hausstock"
    photo(bare / "photo.jpg")
    new = bare / "manifest.json"
    existing = root / "trips/norway/manifest.json"
    original = {**read_json(existing), "visibility": "public", "access": ["inner"]}
    write_json(existing, original, mode=0o640)
    args = [*access, "grant", "outer", "2026/hausstock", str(existing.parent), "Rigi"]
    assert main(args) == 0
    report = capsys.readouterr().err
    assert report.count("Public → Private · outer") == 2 and "--apply" in report
    assert not new.exists() and read_json(existing) == original
    assert main([*args, "--apply"]) == 0
    assert read_json(new) == {"visibility": "private", "access": ["outer"]}
    assert read_json(existing) == {**original, "visibility": "private", "access": ["outer"]}
    assert existing.stat().st_mode & 0o777 == 0o640
    assert read_json(root / "Rigi/manifest.json")["access"] == ["inner", "outer"]
    assert main([*access, "show", "outer", "--paths"]) == 0
    assert capsys.readouterr().out.splitlines() == ["2026/hausstock", "Rigi", "trips/norway"]


def test_grants_leave_inherited_access_alone(batch, capsys):
    root, access = batch
    album = root / "private/nested"
    photo(album / "photo.jpg")
    assert main([*access, "grant", "outer", "private/nested", "--apply"]) == 0
    assert not (album / "manifest.json").exists()
    assert main([*access, "grant", "inner", "trips/norway", "private/nested", "--apply"]) == 1
    assert "blocked by private" in capsys.readouterr().err
    assert "visibility" not in read_json(root / "trips/norway/manifest.json")
    assert not (album / "manifest.json").exists()


def test_public_album_in_guided_grants(batch, monkeypatch):
    root, access = batch
    monkeypatch.setattr("lbx.sharing.interactive", lambda: True)
    picked = []

    def choose(access, action, name):
        from lbx.picker import AlbumSelection

        picked.extend(AlbumSelection(access, action, name).eligible)
        return ["trips/norway"]

    monkeypatch.setattr("lbx.sharing.choose_albums", choose)
    monkeypatch.setattr("lbx.sharing.ask", lambda *args: "yes")
    assert main([*access, "grant", "outer"]) == 0
    assert "trips/norway" in picked
    assert read_json(root / "trips/norway/manifest.json")["visibility"] == "private"


def test_reset_last_local_key_needs_explicit_opt_in(batch, capsys):
    root, access = batch
    owner = root.with_suffix(".owner.json")
    keys = owner.read_bytes()
    args = [*access, "remove", "inner", "Rigi", "private/family"]
    assert main([*args, "--apply"]) == 1
    assert "--reset-visibility" in capsys.readouterr().err
    assert main([*args, "--reset-visibility"]) == 0
    preview = capsys.readouterr().err
    assert "Private · inner → Public" in preview
    assert "Private · outer AND inner → Private · outer" in preview
    assert read_json(root / "Rigi/manifest.json")["access"] == ["inner"]
    assert main([*args, "--reset-visibility", "--apply"]) == 0
    assert read_json(root / "Rigi/manifest.json") == {"title": "Rigi"}
    assert read_json(root / "private/family/manifest.json") == {"title": "Secret album"}
    assert read_json(root / "private/manifest.json")["access"] == ["outer"]
    assert read_json(root / "Winter hike/manifest.json")["access"] == ["inner"]
    assert owner.read_bytes() == keys
    assert main([*args, "--reset-visibility", "--apply"]) == 0


def test_guided_removal_warns_before_making_albums_public(batch, monkeypatch):
    root, access = batch
    monkeypatch.setattr("lbx.sharing.interactive", lambda: True)
    monkeypatch.setattr("lbx.sharing.choose_albums", lambda *args: ["Rigi", "Winter hike"])
    prompts = []

    def decline(label, *args):
        prompts.append(label)
        return "n"

    monkeypatch.setattr("lbx.sharing.ask", decline)
    assert main([*access, "remove", "inner"]) == 0
    assert "2 albums public" in prompts[-1]
    assert read_json(root / "Rigi/manifest.json")["access"] == ["inner"]
