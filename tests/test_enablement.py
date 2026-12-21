import pytest

from conftest import photo
from lbx.cli import initialize, main
from lbx.library import inventory
from lbx.util import LBXError, read_json, write_json


def states(root, owner):
    return {node["path"]: node["enabled"] for node in inventory(root, owner).nodes}


def test_new_and_existing_masters_default_to_hidden_albums(tmp_path):
    root = tmp_path / "photos"
    owner = read_json(initialize(root))
    path = root / "manifest.json"
    assert read_json(path)["default_enabled"] is False
    photo(root / "year/hidden/a.jpg")
    photo(root / "year/explicit/a.jpg")
    write_json(root / "year/explicit/manifest.json", {"enabled": True})
    for settings in ({"default_enabled": False}, {}):
        write_json(path, {"version": "1", "name": "Gallery", **settings})
        assert states(root, owner) == {"": True, "year": True, "year/hidden": False, "year/explicit": True}
    write_json(path, {"version": "1", "name": "Gallery", "default_enabled": True})
    assert states(root, owner)["year/hidden"]
    write_json(root / "year/manifest.json", {"enabled": False})
    assert not any(v for k, v in states(root, owner).items() if k)


def test_default_enabled_is_root_only_and_boolean(library):
    root, _, owner = library
    path = root / "manifest.json"
    original = read_json(path)
    for value in (None, 0, "yes"):
        write_json(path, dict(original, default_enabled=value))
        with pytest.raises(LBXError, match="default_enabled must be true or false"):
            inventory(root, owner)
    write_json(path, original)
    write_json(root / "trips/manifest.json", {"default_enabled": False})
    with pytest.raises(LBXError, match="root manifest"):
        inventory(root, owner)


def test_album_editor_uses_root_default_for_unset_switch(library, monkeypatch, capsys):
    root, _, owner = library
    path = root / "manifest.json"
    write_json(path, dict(read_json(path), default_enabled=False))
    album = root / "trips/new"
    album.mkdir()
    monkeypatch.setattr("lbx.album.ask", lambda *args: "")
    assert main(["album", str(album)]) == 0
    assert "will be disabled" in capsys.readouterr().out
    assert not (album / "manifest.json").exists()
    assert not states(root, owner)["private/family"]
