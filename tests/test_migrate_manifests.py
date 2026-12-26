import pytest

from lbx.util import LBXError, read_json, write_json
from tools.migrate_manifests import migrate


def test_migration_preserves_access_and_nested_video_choices(tmp_path, capsys):
    root = tmp_path / "manifest.json"
    year = tmp_path / "2018/manifest.json"
    leaf = tmp_path / "2018/trip/manifest.json"
    private = tmp_path / ".lbx/manifest.json"
    write_json(root, {"version": "1", "name": "Test", "default_enabled": False, "video": {"upload_mode": "original"}})
    write_json(year, {"enabled": False, "video": {"upload_mode": "disabled", "quality": 23}})
    write_json(
        leaf,
        {"enabled": True, "title": "enabled", "video": {}, "visibility": "private", "access": ["friends"]},
        mode=0o600,
    )
    write_json(private, {"enabled": True})
    assert migrate(tmp_path) == 3
    assert "2018/trip/manifest.json" in capsys.readouterr().out
    assert "default_enabled" in read_json(root)
    assert read_json(leaf)["enabled"] is True
    assert migrate(tmp_path, apply=True) == 3
    assert read_json(root) == {
        "version": "1",
        "name": "Test",
        "default_hidden": True,
        "sync": ["photos", "videos"],
        "video": {"upload_mode": "original"},
    }
    assert read_json(year) == {"hidden": True, "sync": ["photos"], "video": {"upload_mode": "display", "quality": 23}}
    assert read_json(leaf) == {
        "hidden": False,
        "title": "enabled",
        "sync": ["photos", "videos"],
        "video": {},
        "visibility": "private",
        "access": ["friends"],
    }
    assert leaf.stat().st_mode & 0o777 == 0o600
    assert read_json(private) == {"enabled": True}
    assert migrate(tmp_path, apply=True) == 0


@pytest.mark.parametrize("bad", [{"enabled": "true"}, {"enabled": False, "hidden": False}, {"sync": ["oops"]}])
def test_migration_preflights_all_files_before_writing(tmp_path, bad):
    root = tmp_path / "manifest.json"
    write_json(root, {"version": "1", "name": "Test", "default_enabled": True})
    write_json(tmp_path / "trip/manifest.json", bad)
    with pytest.raises(LBXError, match="trip"):
        migrate(tmp_path, apply=True)
    assert "default_enabled" in read_json(root)


def test_migration_refuses_linked_manifest(tmp_path):
    write_json(tmp_path / "manifest.json", {"version": "1", "name": "Test"})
    write_json(tmp_path / "other.json", {"enabled": True})
    (tmp_path / "trip").mkdir()
    (tmp_path / "trip/manifest.json").symlink_to(tmp_path / "other.json")
    with pytest.raises(LBXError, match="link"):
        migrate(tmp_path, apply=True)
    assert read_json(tmp_path / "other.json") == {"enabled": True}
