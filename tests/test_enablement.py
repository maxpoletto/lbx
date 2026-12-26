import io
import sys

import pytest

from conftest import connect_to_test_server, photo
from lbx.cli import initialize, main
from lbx.library import inventory
from lbx.util import LBXError, read_json, write_json


def states(root, owner):
    return {node["path"]: node["enabled"] for node in inventory(root, owner).nodes}


def test_new_and_existing_masters_default_to_hidden_albums(tmp_path):
    root = tmp_path / "photos"
    owner = read_json(initialize(root))
    path = root / "manifest.json"
    assert read_json(path)["default_hidden"] is True
    photo(root / "year/hidden/a.jpg")
    photo(root / "year/explicit/a.jpg")
    write_json(root / "year/explicit/manifest.json", {"hidden": False})
    for settings in ({"default_hidden": True}, {}):
        write_json(path, {"version": "1", "name": "Gallery", "site_id": owner["site_id"], **settings})
        assert states(root, owner) == {"": True, "year": True, "year/hidden": False, "year/explicit": True}
    write_json(path, {"version": "1", "name": "Gallery", "site_id": owner["site_id"], "default_hidden": False})
    assert states(root, owner)["year/hidden"]
    write_json(root / "year/manifest.json", {"hidden": True})
    assert not any(v for k, v in states(root, owner).items() if k)


def test_default_hidden_is_root_only_and_boolean(library):
    root, _, owner = library
    path = root / "manifest.json"
    original = read_json(path)
    for value in (None, 0, "yes"):
        write_json(path, dict(original, default_hidden=value))
        with pytest.raises(LBXError, match="default_hidden must be true or false"):
            inventory(root, owner)
    write_json(path, original)
    write_json(root / "trips/manifest.json", {"default_hidden": True})
    with pytest.raises(LBXError, match="root manifest"):
        inventory(root, owner)


def test_album_editor_uses_root_default_for_unset_switch(library, monkeypatch, capsys):
    root, _, owner = library
    path = root / "manifest.json"
    write_json(path, dict(read_json(path), default_hidden=True))
    album = root / "trips/new"
    album.mkdir()
    monkeypatch.setattr("lbx.album.ask", lambda *args: "")
    assert main(["album", str(album)]) == 0
    assert "will be hidden" in capsys.readouterr().out
    assert not (album / "manifest.json").exists()
    assert not states(root, owner)["private/family"]


def test_last_collection_key_disables_and_warns_about_only_newly_hidden_albums(library, capsys):
    root, _, _ = library
    photo(root / "private/other/nested/extra.jpg")
    photo(root / "private/off/skip.jpg")
    write_json(root / "private/off/manifest.json", {"hidden": True})
    child = root / "private/family/manifest.json"
    original = child.read_bytes()
    args = ["--root", str(root), "access", "remove", "outer", "private"]
    assert main(args) == 0
    before = capsys.readouterr().err
    assert "Warning" in before and "2 albums" in before and "2 photos" in before
    assert "private/family" in before and "private/other/nested" in before
    assert "private/off" not in before
    assert "hidden" not in read_json(root / "private/manifest.json")
    assert main([*args, "--apply"]) == 0
    assert "private/family" in capsys.readouterr().err
    assert read_json(root / "private/manifest.json") == {"title": "Secret folder", "hidden": True}
    assert child.read_bytes() == original


def test_prepare_key_on_hidden_album_without_enabling_it(library):
    root, _, owner = library
    write_json(root / "trips/norway/manifest.json", {"hidden": True, "title": "Keep"})
    args = ["--root", str(root), "access"]
    assert main([*args, "grant", "inner", "trips/norway", "--apply"]) == 0
    assert read_json(root / "trips/norway/manifest.json") == {
        "title": "Keep",
        "visibility": "private",
        "access": ["inner"],
        "hidden": True,
    }
    assert not states(root, owner)["trips/norway"]


def test_clearing_local_keys_in_editor_disables_album(library, monkeypatch, capsys):
    root, _, _ = library
    album = root / "private/family"
    answers = {"Key name": "-", "Save changes?": "yes"}

    def answer(label, *args):
        return answers.pop(label, "")

    monkeypatch.setattr("lbx.album.ask", answer)
    assert main(["album", str(album)]) == 0
    assert "will be hidden" in capsys.readouterr().out
    assert read_json(album / "manifest.json") == {"hidden": True, "title": "Secret album"}


@pytest.mark.parametrize("setting", ["Show the library", "Show albums that"])
def test_root_editor_previews_effect_on_albums_before_saving(library, monkeypatch, capsys, setting):
    root, _, _ = library
    before = (root / "manifest.json").read_bytes()

    def answer(label, *args):
        if label == "Save changes?":
            warning = capsys.readouterr().err
            assert "Warning" in warning and "2 albums" in warning
            assert "private/family" in warning and "trips/norway" in warning
            return "n"
        return "no" if label.startswith(setting) else ""

    monkeypatch.setattr("lbx.album.ask", answer)
    assert main(["album", str(root)]) == 0
    assert (root / "manifest.json").read_bytes() == before


def test_enable_batch_without_keys_from_shell_or_pipe(tmp_path, monkeypatch, capsys):
    root = tmp_path / "photos"
    initialize(root, library="family")
    for name in ["A B", "C", "D"]:
        photo(root / name / "pic.jpg")
    args = ["family", "access", "show"]
    paths = ["A B", str(root / "C"), "C"]
    assert main([*args, *paths]) == 0
    preview = capsys.readouterr().err
    assert "2 albums" in preview and "Hidden → Public" in preview and "--apply" in preview
    a = root / "A B/manifest.json"
    assert not a.exists()
    assert main([*args, *paths, "missing", "--apply"]) == 1
    assert not a.exists()
    monkeypatch.setattr(sys, "stdin", io.StringIO("\0".join(paths) + "\0"))
    assert main([*args, "--from0", "--apply"]) == 0
    assert "lbx family sync" in capsys.readouterr().err
    assert read_json(a) == read_json(root / "C/manifest.json") == {"hidden": False}
    assert not (root / "D/manifest.json").exists()
    before = a.stat().st_mtime_ns
    assert main([*args, *paths, "--apply"]) == 0
    assert a.stat().st_mtime_ns == before
    assert main(["family", "access", "hide", *paths, "--apply"]) == 0
    assert read_json(a) == read_json(root / "C/manifest.json") == {"hidden": True}


def test_disabling_collection_warns_and_restores_only_enabled_descendants(library, capsys):
    root, _, owner = library
    photo(root / "private/other/off/p.jpg")
    photo(root / "private/other/on/p.jpg")
    photo(root / "private/other/on/q.jpg")
    write_json(root / "private/other/off/manifest.json", {"hidden": True})
    folder = root / "private/manifest.json"
    child = root / "private/family/manifest.json"
    before, child_before = read_json(folder), child.read_bytes()
    args = ["--root", str(root), "access"]
    assert main([*args, "hide", "private"]) == 0
    message = capsys.readouterr().err
    assert "Warning" in message and "2 albums (3 photos)" in message
    assert "private/family" in message and "private/other/on" in message
    assert "private/other/off" not in message
    assert read_json(folder) == before
    assert main([*args, "hide", "private", "--apply"]) == 0
    assert "2 albums (3 photos)" in capsys.readouterr().err
    assert read_json(folder) == dict(before, hidden=True)
    assert not states(root, owner)["private/family"]
    assert main([*args, "show", "private", "--apply"]) == 0
    assert "Private · outer AND inner" in capsys.readouterr().err
    assert read_json(folder) == dict(before, hidden=False)
    assert child.read_bytes() == child_before
    assert not (root / "private/other/on/manifest.json").exists()
    current = states(root, owner)
    assert current["private/family"] and current["private/other/on"] and not current["private/other/off"]


def test_enable_requires_all_blocking_collections_in_same_batch(library, capsys):
    root, _, owner = library
    args = ["--root", str(root), "access"]
    assert main([*args, "hide", "private", ".", "private/family", "--apply"]) == 0
    assert "2 albums (2 photos)" in capsys.readouterr().err
    assert main([*args, "show", "private/family", ".", "--apply"]) == 1
    warning = capsys.readouterr().err
    assert "hidden collection private" in warning
    assert not states(root, owner)[""]
    assert main([*args, "show", "private/family", "private", ".", "--apply"]) == 0
    assert "2 albums (2 photos)" in capsys.readouterr().err
    assert all(states(root, owner).values())


def test_access_switches_publish_only_on_sync(library, deployed, monkeypatch):
    root, _, owner = library
    app, _, _ = deployed
    calls = connect_to_test_server(monkeypatch, app)
    client = app.test_client()
    page = "/private/family/secret.jpg"
    invitation = page + "?" + "&".join("key=" + value["token"] for value in owner["access"].values())
    assert client.get(invitation, follow_redirects=True).status_code == 200
    args = ["--root", str(root), "access"]
    assert main(["--server", "photos.example", "access", "hide", "private", "--apply"]) == 1
    assert main([*args, "hide", "private", "--apply"]) == 0
    assert not calls and client.get(page).status_code == 200
    assert main(["sync", str(root)]) == 0
    assert client.get(page).status_code in (403, 404)
    assert main([*args, "show", "private", "--apply"]) == 0
    assert main(["sync", str(root)]) == 0
    assert app.test_client().get(page).status_code == 403
    assert client.get(page).status_code == 200


def test_guided_switch_shows_impact_before_confirmation(library, monkeypatch, capsys):
    root, _, _ = library
    monkeypatch.setattr("lbx.sharing.interactive", lambda: True)
    monkeypatch.setattr("lbx.sharing.choose_albums", lambda edit: ["private"])

    def answer(label, *args, **kwargs):
        if label.startswith("Action"):
            assert "hide" in kwargs["choices"]
            return "hide"
        assert "hide 1 album" in label
        assert "private/family" in capsys.readouterr().err
        return "n"

    monkeypatch.setattr("lbx.sharing.ask", answer)
    assert main(["--root", str(root), "access"]) == 0
    assert "hidden" not in read_json(root / "private/manifest.json")


def test_sync_warns_for_published_albums_hidden_by_manual_edits(library, deployed, monkeypatch, capsys):
    root, _, _ = library
    app, repo, _ = deployed
    connect_to_test_server(monkeypatch, app)
    args = ["sync", str(root)]
    before = repo.state()
    photo(root / "private/new/pic.jpg")
    write_json(root / "private/manifest.json", {"hidden": True})
    assert main([*args, "--dry-run"]) == 0
    warning = capsys.readouterr().err
    assert "1 album (1 photo)" in warning and "private/family" in warning
    assert "private/new" not in warning and "trips/norway" not in warning
    assert repo.state() == before

    # An existing library without default_hidden may hide every published album.
    path = root / "manifest.json"
    data = read_json(path)
    del data["default_hidden"]
    write_json(path, data)
    assert main([*args, "--dry-run"]) == 0
    warning = capsys.readouterr().err
    assert "2 albums (2 photos)" in warning and "private/family" in warning and "trips/norway" in warning
    assert main(args) == 0
    summary = capsys.readouterr().err
    assert "2 albums (2 photos)" in summary and "--dry-run" in summary
    assert "private/family" not in summary
    assert main([*args, "--dry-run"]) == 0
    assert "would hide" not in capsys.readouterr().err


def test_preview_and_publish_reenabled_albums_without_uploads(library, deployed, monkeypatch, capsys):
    root, _, owner = library
    app, repo, _ = deployed
    client = app.test_client()
    calls = connect_to_test_server(monkeypatch, app)
    sync = ["sync", str(root), "--no-progress"]
    year = root / "1900"
    for album in ("first", "early prints", "family photos"):
        photo(year / album / "pic.jpg")
    write_json(year / "early prints/manifest.json", {"hidden": True})
    private = {"visibility": "private", "access": ["outer"]}
    write_json(year / "family photos/manifest.json", dict(private, hidden=True))
    assert main(sync) == 0
    revision = repo.state()["revision"]
    assert client.get("/1900").data.count(b'class="cover album-card"') == 1

    write_json(year / "early prints/manifest.json", {"hidden": False})
    write_json(year / "family photos/manifest.json", dict(private, hidden=False))
    capsys.readouterr()
    calls.clear()
    assert main([*sync, "--dry-run"]) == 0
    preview = capsys.readouterr()
    assert "0 source uploads" in preview.out
    assert owner["server"] in preview.out and f"revision {revision}" in preview.out
    assert "show 2 albums (2 photos)" in preview.err
    assert "1900/early prints  Public" in preview.err
    assert "1900/family photos  Private" in preview.err
    assert "1900/first" not in preview.err
    assert repo.state()["revision"] == revision
    assert client.get("/1900").data.count(b'class="cover album-card"') == 1

    assert main(sync) == 0
    assert calls == ["sync/negotiate", "sync/negotiate", "sync/commit"]
    page = client.get("/1900").data
    assert page.count(b'class="cover album-card"') == 2
    assert b'href="/1900/early%20prints"' in page and b"family%20photos" not in page
    assert client.get("/1900/early%20prints").status_code == 200
    shared = client.get("/1900", query_string={"key": owner["access"]["outer"]["token"]}, follow_redirects=True)
    assert shared.data.count(b'class="cover album-card"') == 3
    assert main([*sync, "--dry-run"]) == 0
    assert "would enable" not in capsys.readouterr().err


def test_collection_editor_previews_inherited_visibility_without_editing_children(library, monkeypatch, capsys):
    root, _, owner = library
    folder = root / "2018"
    write_json(root / "manifest.json", dict(read_json(root / "manifest.json"), default_hidden=True))
    photo(folder / "A/trip/photo.jpg")
    photo(folder / "B/hidden.jpg")
    child = folder / "A/trip/manifest.json"
    write_json(child, {"hidden": False, "visibility": "private", "access": ["inner"]})
    before = child.read_bytes()
    answers = iter([("yes", "n"), ("no", "-")])

    def answer(label, current="", choices=()):
        if label.startswith("Show the collection"):
            expected, response = next(answers)
            assert current == expected
            return response
        if label == "Save changes?":
            preview = capsys.readouterr().err
            assert "1 album (1 photo)" in preview and "2018/A/trip" in preview
            assert "2018/B" not in preview and "trips/norway" not in preview
            return "y"
        assert not label.startswith(("Highlight photo", "Title photo", "Library name"))
        return ""

    monkeypatch.setattr("lbx.album.ask", answer)
    path = folder / "manifest.json"
    assert main(["album", str(folder) + "/"]) == 0
    assert read_json(path) == {"hidden": True}
    assert not states(root, owner)["2018/A/trip"]
    assert main(["--root", str(root), "album", "2018"]) == 0
    assert read_json(path) == {}
    assert states(root, owner)["2018/A/trip"] and not states(root, owner)["2018/B"]
    assert child.read_bytes() == before
