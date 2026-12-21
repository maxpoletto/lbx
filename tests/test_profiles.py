import pytest

from conftest import connect_to_test_server, photo
from lbx.cli import initialize, main
from lbx.util import read_json, write_json


def test_register_find_rename_move_and_forget(library, tmp_path, capsys, monkeypatch):
    root, owner, original = library
    assert main(["library", "add", "my-photos", "--root", str(root), "--server", "foo:8001"]) == 0
    config = tmp_path / "config/lbx/libraries" / original["site_id"] / "config.json"
    assert read_json(config)["server"] == "https://foo:8001"
    assert config.parent.stat().st_mode & 0o777 == 0o700
    assert main(["library", "list"]) == 0
    out = capsys.readouterr().out
    assert "my-photos" in out and str(root) in out
    for secret in (original["api_key"], original["access"]["inner"]["token"]):
        assert secret not in out + config.read_text()
    assert main(["my-photos", "tree"]) == 0
    assert main(["--root", str(root), "tree"]) == 0
    assert main(["library", "rename", "my-photos", "archive"]) == 0
    assert main(["my-photos", "tree"]) == 1
    assert main(["archive", "tree"]) == 0
    other = tmp_path / "other"
    initialize(other)
    assert main(["library", "set", "archive", "--root", str(other)]) == 1
    moved = root.rename(tmp_path / "new")
    assert main(["archive", "tree"]) == 1
    assert not root.exists()
    assert main(["library", "set", "archive", "--root", str(moved)]) == 0
    monkeypatch.chdir(moved / "trips/norway")
    assert main(["tree"]) == 0
    assert main(["library", "forget", "archive"]) == 0
    assert not config.exists() and read_json(owner) == original
    assert (moved / ".lbx/identity.json").exists()


def test_named_init_and_album_paths(tmp_path, monkeypatch, capsys):
    root = tmp_path / "master"
    assert main(["init", str(root), "--library", "photos", "--server", "https://photos.example"]) == 0
    identity = read_json(root / ".lbx/identity.json")
    directory = tmp_path / "config/lbx/libraries" / identity["site_id"]
    owner = directory / "owner.json"
    assert read_json(owner)["site_id"] == identity["site_id"]
    assert owner.stat().st_mode & 0o777 == 0o600
    assert not (tmp_path / "master.owner.json").exists()
    photo(root / "trip/1.jpg")
    assert main(["photos", "tree"]) == 0
    assert main(["tree", str(root)]) == 0
    called = []
    monkeypatch.setattr(
        "lbx.album.edit_album", lambda path, credentials, library_name: called.append((path, credentials, library_name))
    )
    assert main(["photos", "album", "trip"]) == 0
    assert called == [(root / "trip", owner, "photos")]
    assert main(["photos", "album", "../other"]) == 1
    assert main(["photos", "tree", "--data", "x"]) != 0
    assert main(["library", "forget", "photos"]) == 0
    assert owner.exists()


@pytest.mark.parametrize("name", ["sync", "help", "--oops", "../escape", "two words"])
def test_invalid_names_cannot_initialize(tmp_path, name):
    root = tmp_path / "master"
    assert main(["init", str(root), "--library=" + name]) == 1
    assert not root.exists()


def test_profile_conflicts_and_wrong_owner(library, tmp_path):
    root, owner, original = library
    add = ["library", "add", "mine", "--root", str(root)]
    assert main(add) == 0
    assert main(add) == 1
    assert main(["library", "add", "extra", "--root", str(root)]) == 1
    assert main(["init", str(tmp_path / "new"), "--library", "mine"]) == 1
    write_json(owner, dict(original, site_id="0" * 32))
    assert main(["mine", "tree"]) == 1


def test_registered_sync_uses_registered_origin(library, deployed, monkeypatch):
    root, _, _ = library
    app, _, _ = deployed
    calls = connect_to_test_server(monkeypatch, app)
    assert main(["library", "add", "mine", "--root", str(root), "--server", "photos.test"]) == 0
    assert main(["mine", "sync", "--server", "https://other.test"]) == 1
    assert not calls
    assert main(["mine", "sync"]) == 0
    assert calls == ["sync/negotiate"]


def test_empty_selectors_never_fall_back_to_the_working_master(library, monkeypatch):
    root, owner, _ = library
    monkeypatch.chdir(root)
    before = owner.read_bytes()
    for option in ("--server", "--library", "--root"):
        assert main([option, "", "access", "create", "unexpected"]) == 1
    assert owner.read_bytes() == before


def test_owner_option_on_access_is_preserved_by_subcommands(library, tmp_path):
    root, owner, credentials = library
    custom = tmp_path / "custom.json"
    write_json(custom, credentials, private=True)
    assert main(["--root", str(root), "access", "--credentials", str(custom), "create", "other"]) == 0
    assert read_json(owner) == credentials
    assert "other" in read_json(custom)["access"]


def test_named_access_targets_profile_and_uses_its_public_origin(library, capsys):
    root, _, _ = library
    assert main(["library", "add", "mine", "--root", str(root), "--server", "photos.example"]) == 0
    assert main(["mine", "access", "grant", "outer", "private/family", "--apply"]) == 0
    assert main(["mine", "access", "share", "private/family", "--key", "outer"]) == 0
    assert capsys.readouterr().out.startswith("https://photos.example/private/family?key=")


def test_named_access_hints_use_the_library_name(library, capsys):
    root, _, _ = library
    assert main(["library", "add", "my-photos", "--root", str(root)]) == 0
    assert main(["my-photos", "access", "create", "outdoors"]) == 0
    created = capsys.readouterr().out
    assert "Run lbx my-photos sync" in created and "--credentials" not in created
    assert main(["my-photos", "access", "grant", "outdoors", "trips/norway", "--apply"]) == 0
    saved = capsys.readouterr().err
    assert "Saved 1 album. Run lbx my-photos sync" in saved and "--credentials" not in saved


def test_hash_cache_is_private_and_lives_by_the_profile(library, tmp_path):
    from lbx.library import scan

    root, _, owner = library
    scan(root, owner)
    cache = tmp_path / "config/lbx/libraries" / owner["site_id"] / "hash-cache.json"
    assert "trips/norway/fjord.jpg" in read_json(cache)
    assert cache.stat().st_mode & 0o777 == 0o600
    assert not (root / ".lbx/hash-cache.json").exists()
