import shutil

import pytest

from lbx.library import scan
from lbx.util import LBXError, read_json, write_json
from conftest import photo


def test_defaults_inheritance_and_localized_metadata(library):
    root, _, credentials = library
    snapshot, files, _ = scan(root, credentials)
    assert len(files) == 2  # include:* includes ordinary filenames.
    norway = next(n for n in snapshot["nodes"] if n["path"] == "trips/norway")
    assert norway["tags"] == ["summer", "travel"]
    assert norway["title"]["it"] == "Norvegia"
    family = next(n for n in snapshot["nodes"] if n["path"] == "private/family")
    assert family["acl"] == [["outer"], ["inner"]]
    assert all("token" not in key for key in snapshot["access"])
    assert "outer-secret" not in str(snapshot)


def test_child_first_case_sensitive_filename_globs(library):
    root, _, credentials = library
    photo(root / "trips/norway/another.JPG", "red")
    manifest = read_json(root / "trips/manifest.json")
    manifest["filter"] = ["exclude:*.jpg"]
    write_json(root / "trips/manifest.json", manifest)
    leaf = read_json(root / "trips/norway/manifest.json")
    leaf["filter"] = ["include:fjord.jpg"]
    write_json(root / "trips/norway/manifest.json", leaf)
    snapshot, _, _ = scan(root, credentials)
    assert {m["filename"] for m in snapshot["media"]} == {"fjord.jpg", "another.JPG", "secret.jpg"}


def test_image_change_detected_without_manifest_change(library):
    root, _, credentials = library
    first, _, _ = scan(root, credentials)
    photo(root / "trips/norway/fjord.jpg", "blue")
    second, _, _ = scan(root, credentials)
    old = next(m["source_hash"] for m in first["media"] if m["filename"] == "fjord.jpg")
    new = next(m["source_hash"] for m in second["media"] if m["filename"] == "fjord.jpg")
    assert old != new


def test_duplicate_json_keys_rejected(library):
    root, _, credentials = library
    (root / "trips/norway/manifest.json").write_text('{"title":"One", "title":"Two"}')
    with pytest.raises(LBXError, match="Duplicate JSON key"):
        scan(root, credentials)


@pytest.mark.parametrize("change", [
    {"visibility": "private", "access": []}, {"sort_order": "exif_time"},
    {"filter": ["ignore:*"]}, {"unknown": True}, {"aliases": ["../escape"]},
    {"enabled": "false"}, {"access": ["missing-key"]}, {"title_photo": "missing.jpg"}, {"sort_order": []},
])
def test_bad_manifest_rejected(library, change):
    root, _, credentials = library
    path = root / "trips/norway/manifest.json"
    write_json(path, dict(read_json(path), **change))
    with pytest.raises(LBXError):
        scan(root, credentials)


def test_mixed_directories_rejected(library):
    root, _, credentials = library
    photo(root / "trips/loose.jpg")
    with pytest.raises(LBXError, match="leaf album"):
        scan(root, credentials)


def test_duplicate_alias_rejected(library):
    root, _, credentials = library
    manifest = read_json(root / "private/family/manifest.json")
    write_json(root / "private/family/manifest.json", dict(manifest, aliases=["north"]))
    with pytest.raises(LBXError, match="Duplicate alias"):
        scan(root, credentials)


def test_symlinks_rejected(library):
    root, _, credentials = library
    (root / "trips/norway/link.jpg").symlink_to(root / "private/family/secret.jpg")
    with pytest.raises(LBXError, match="symlinks"):
        scan(root, credentials)


def test_disable_ands_through_descendants(library):
    root, _, credentials = library
    write_json(root / "trips/manifest.json", {"enabled": False})
    snapshot, _, _ = scan(root, credentials)
    assert not next(n for n in snapshot["nodes"] if n["path"] == "trips/norway")["enabled"]
