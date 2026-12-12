import pytest

from conftest import photo
from lbx.album import library_tags, load_album
from lbx.library import scan
from lbx.util import LBXError, write_json


def test_album_uses_same_inheritance_and_cover_choices_as_sync(library):
    root, _, credentials = library
    directory = root / "trips/norway"
    write_json(root / "manifest.json", {"version": "1", "name": "Archive", "tags": ["photos"],
                                       "sort_order": "mtime", "filter": ["exclude:*.JPG"]})
    write_json(directory.parent / "manifest.json", {"tags": ["travel"], "sort_order": "name:rev",
                                                    "filter": ["include:keep*"]})
    write_json(directory / "manifest.json", {"tags": ["summer"], "filter": ["exclude:keep-out*"]})
    for name in ("keep.JPG", "skip.JPG", "keep-out.jpg", ".hidden.jpg"):
        photo(directory / name)

    album = load_album(directory)
    assert album.root == root
    assert album.inherited_sort == "name:rev"
    assert album.inherited_tags == {"photos", "travel"}
    assert album.photos == ["fjord.jpg", "keep.JPG"]
    assert not (root / ".lbx/hash-cache.json").exists()

    snapshot, _, _ = scan(root, credentials)
    assert album.photos == [m["filename"] for m in snapshot["media"] if m["album"] == "trips/norway"]


def test_tag_suggestions_include_photo_tags_and_skip_hidden_and_linked_trees(library, tmp_path):
    root, _, _ = library
    write_json(root / "2024/album/manifest.json", {"tags": ["summer", "Sicilia"],
                                                 "media": {"a.jpg": {"tags": ["New York"]}}})
    write_json(root / ".hidden/manifest.json", {"tags": ["hidden"]})
    write_json(tmp_path / "other/manifest.json", {"tags": ["outside"]})
    (root / "linked").symlink_to(tmp_path / "other", target_is_directory=True)
    (root / "linked-file").mkdir()
    (root / "linked-file/manifest.json").symlink_to(tmp_path / "other/manifest.json")
    assert library_tags(root) == {"summer", "travel", "Sicilia", "New York"}


def test_reject_root_folder_and_linked_album_or_manifest(library):
    root, _, _ = library
    for directory in (root, root / "trips"):
        with pytest.raises(LBXError, match="leaf album"):
            load_album(directory)
    (root / "linked").symlink_to(root / "trips/norway", target_is_directory=True)
    with pytest.raises(LBXError, match="symlinks"):
        load_album(root / "linked")
    (root / "new").mkdir()
    (root / "new/manifest.json").symlink_to(root / "trips/norway/manifest.json")
    with pytest.raises(LBXError, match="symlinks"):
        load_album(root / "new")
