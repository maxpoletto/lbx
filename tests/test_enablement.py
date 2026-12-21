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


def test_last_collection_key_disables_and_warns_about_only_newly_hidden_albums(library, capsys):
    root, _, _ = library
    photo(root / "private/other/nested/extra.jpg")
    photo(root / "private/off/skip.jpg")
    write_json(root / "private/off/manifest.json", {"enabled": False})
    child = root / "private/family/manifest.json"
    original = child.read_bytes()
    args = ["--root", str(root), "access", "remove", "outer", "private"]
    assert main(args) == 0
    before = capsys.readouterr().err
    assert "Warning" in before and "2 albums" in before and "2 photos" in before
    assert "private/family" in before and "private/other/nested" in before
    assert "private/off" not in before
    assert "enabled" not in read_json(root / "private/manifest.json")
    assert main([*args, "--apply"]) == 0
    assert "private/family" in capsys.readouterr().err
    assert read_json(root / "private/manifest.json") == {"title": "Secret folder", "enabled": False}
    assert child.read_bytes() == original


def test_prepare_key_on_hidden_album_without_enabling_it(library):
    root, _, owner = library
    write_json(root / "trips/norway/manifest.json", {"enabled": False, "title": "Keep"})
    args = ["--root", str(root), "access"]
    assert main([*args, "grant", "inner", "trips/norway", "--apply"]) == 0
    assert read_json(root / "trips/norway/manifest.json") == {
        "title": "Keep",
        "visibility": "private",
        "access": ["inner"],
        "enabled": False,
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
    assert "will be disabled" in capsys.readouterr().out
    assert read_json(album / "manifest.json") == {"enabled": False, "title": "Secret album"}


@pytest.mark.parametrize("setting", ["Enable the library", "Enable albums that"])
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
