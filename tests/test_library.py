import pytest

from conftest import photo
from lbx import profiles
from lbx.library import LibraryValidationError, scan
from lbx.util import LBXError, read_json, write_json


@pytest.mark.parametrize("value", ["summer", [" "], ["a", "a"], [42], None])
def test_featured_tags_must_be_an_ordered_list_of_distinct_names(library, value):
    root, _, credentials = library
    path = root / "manifest.json"
    write_json(path, dict(read_json(path), featured_tags=value))
    with pytest.raises(LibraryValidationError, match="featured_tags"):
        scan(root, credentials)


def test_featured_tags_are_root_only_and_do_not_assign_tags(library):
    root, _, credentials = library
    path = root / "manifest.json"
    assert "featured_tags" not in scan(root, credentials)[0]["site"]
    for tags in ([], ["travel", "summer", "unused"]):
        write_json(path, dict(read_json(path), featured_tags=tags))
        snapshot, _, _ = scan(root, credentials)
        assert snapshot["site"]["featured_tags"] == tags
        assert all("unused" not in item["tags"] for item in snapshot["media"])
    write_json(root / "trips/manifest.json", {"featured_tags": []})
    with pytest.raises(LibraryValidationError, match="root manifest"):
        scan(root, credentials)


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


@pytest.mark.parametrize("manifest", [None, {}, {"sort_order": "name"}])
def test_album_defaults_without_local_metadata(library, manifest):
    root, _, credentials = library
    album = root / "my_trip-2025"
    photo(album / "DSC_0123.edit.JPG")
    if manifest is not None:
        write_json(album / "manifest.json", manifest)
    snapshot, _, _ = scan(root, credentials)
    node = next(n for n in snapshot["nodes"] if n["path"] == "my_trip-2025")
    item = next(m for m in snapshot["media"] if m["album"] == node["path"])
    assert node["kind"] == "album"
    assert node["title"] == "my_trip-2025"
    assert node["description"] == ""
    assert node["tags"] == item["tags"] == []
    assert item["title"] == item["caption"] == "DSC_0123.edit"


@pytest.mark.parametrize("enabled", [True, False])
def test_manifestless_album_inherits_parent_controls(library, enabled):
    root, _, credentials = library
    (root / "private/family/manifest.json").unlink()
    photo(root / "private/family/skip.jpg")
    write_json(
        root / "private/manifest.json",
        {
            "title": "Private",
            "description": "Parent description",
            "tags": ["family"],
            "visibility": "private",
            "access": ["outer"],
            "enabled": enabled,
            "sort_order": "name:rev",
            "filter": ["exclude:skip*"],
        },
    )
    site = read_json(root / "manifest.json")
    write_json(root / "manifest.json", dict(site, max_size=128))
    snapshot, _, _ = scan(root, credentials)
    node = next(n for n in snapshot["nodes"] if n["path"] == "private/family")
    assert node["title"] == "family"
    assert node["description"] == ""  # A parent's description is not inherited.
    assert node["tags"] == ["family"]
    assert node["acl"] == [["outer"]]
    assert node["enabled"] is enabled
    assert node["sort_order"] == "name:rev"
    assert snapshot["site"]["max_size"] == 128
    assert [m["filename"] for m in snapshot["media"] if m["album"] == node["path"]] == ["secret.jpg"]


def test_root_manifest_is_still_required(library):
    root, _, credentials = library
    (root / "manifest.json").unlink()
    with pytest.raises(LBXError, match="manifest.json is required"):
        scan(root, credentials)


def test_manifestless_album_can_have_readme_description(library):
    root, _, credentials = library
    (root / "trips/norway/manifest.json").unlink()
    (root / "trips/norway/readme.md").write_text("Album notes.", encoding="utf-8")
    snapshot, _, _ = scan(root, credentials)
    node = next(n for n in snapshot["nodes"] if n["path"] == "trips/norway")
    assert node["description"] == "Album notes."


@pytest.mark.parametrize("caption", ["Sunrise", {"en": "Sunrise", "it": "Alba"}, ""])
def test_album_metadata_can_override_defaults_without_title(library, caption):
    root, _, credentials = library
    write_json(
        root / "trips/norway/manifest.json",
        {
            "description": "Album description",
            "tags": ["local"],
            "media": {"fjord.jpg": {"title": "Custom title", "caption": caption, "tags": ["photo"]}},
        },
    )
    snapshot, _, _ = scan(root, credentials)
    node = next(n for n in snapshot["nodes"] if n["path"] == "trips/norway")
    item = next(m for m in snapshot["media"] if m["album"] == node["path"])
    assert node["title"] == "norway"
    assert node["description"] == "Album description"
    assert node["tags"] == ["local", "travel"]
    assert item["title"] == "Custom title"
    assert item["caption"] == caption
    assert item["tags"] == ["local", "photo", "travel"]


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


@pytest.mark.parametrize(
    "change",
    [
        {"visibility": "private", "access": []},
        {"sort_order": "exif_time"},
        {"filter": ["ignore:*"]},
        {"unknown": True},
        {"aliases": ["../escape"]},
        {"enabled": "false"},
        {"access": ["missing-key"]},
        {"title_photo": "missing.jpg"},
        {"sort_order": []},
    ],
)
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


def test_preflight_collects_errors_and_warnings_before_hashing(library, monkeypatch):
    root, _, credentials = library
    for directory in ("1900/Lettere e documenti", "1900/Lettere e documenti/nested", "2000/Trip"):
        photo(root / directory / "loose.jpg")
        photo(root / directory / "child/photo.jpg")
    photo(root / "2001/Broken/photo.jpg")
    (root / "2001/Broken/manifest.json").write_text("{broken", encoding="utf-8")
    write_json(root / "2002/Restricted/manifest.json", {"visibility": "private", "access": []})
    write_json(root / "2002/Restricted/child/manifest.json", {"sort_order": "invalid"})
    photo(root / "2002/Restricted/child/photo.jpg")
    write_json(root / "2003/Alias/manifest.json", {"aliases": ["north"]})
    photo(root / "2003/Alias/photo.jpg")
    write_json(root / "2004/Notes/manifest.json", {"media": {"missing.jpg": {"caption": "Absent"}}})
    write_json(root / "2005/Cover/manifest.json", {"title_photo": "missing.jpg"})
    (root / "notes.txt").write_text("Non-media file", encoding="utf-8")
    cache = profiles.cache_path(profiles.identity_id(root))
    cache.write_text('{"previous":"untouched"}\n', encoding="utf-8")
    before = cache.read_bytes()

    def must_not_hash(*args, **kwargs):
        pytest.fail("Photo hashing started before the preflight passed")

    monkeypatch.setattr("lbx.library.hashlib.file_digest", must_not_hash)
    with pytest.raises(LibraryValidationError) as result:
        scan(root, credentials)

    message = str(result.value)
    assert len(result.value.errors) == 8
    assert len(result.value.warnings) == 2
    for path in (
        "1900/Lettere e documenti",
        "1900/Lettere e documenti/nested",
        "2000/Trip",
        "2001/Broken/manifest.json",
        "2002/Restricted/manifest.json",
        "2002/Restricted/child/manifest.json",
        "2003/Alias/manifest.json",
        "2005/Cover/manifest.json",
    ):
        assert str(root / path) in message
    assert "Warnings (do not block sync)" in message
    assert str(root / "notes.txt") in message
    assert "metadata refers to absent or filtered photos" in message
    assert "Move loose photos" in message
    assert "Any existing server gallery is unchanged" in message
    assert cache.read_bytes() == before


def test_scan_collects_media_read_errors(library, monkeypatch):
    root, _, credentials = library
    open_file = type(root).open

    def denied(path, *args, **kwargs):
        if path.name in ("fjord.jpg", "secret.jpg"):
            raise PermissionError("Simulated unreadable photo")
        return open_file(path, *args, **kwargs)

    monkeypatch.setattr(type(root), "open", denied)
    with pytest.raises(LibraryValidationError) as result:
        scan(root, credentials)

    assert len(result.value.errors) == 2
    assert str(root / "trips/norway/fjord.jpg") in str(result.value)
    assert str(root / "private/family/secret.jpg") in str(result.value)
    assert not any(profiles.directory().glob("*/hash-cache.json"))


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
