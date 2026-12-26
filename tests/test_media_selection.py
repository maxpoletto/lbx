import pytest

from conftest import photo
from lbx.cli import main
from lbx.library import inventory, scan
from lbx.util import LBXError, read_json, write_json


@pytest.mark.parametrize("value", [False, None, "both", ["photo"], ["videos", "videos"], [1]])
def test_invalid_sync_fails_before_publication(library, value):
    root, _, owner = library
    write_json(root / "trips/manifest.json", {"sync": value})
    with pytest.raises(LBXError, match="sync"):
        inventory(root, owner)


def test_sync_selection_inherits_and_exclusion_skips_the_entire_branch(library, capsys):
    root, _, owner = library
    album = root / "trips/norway"
    write_json(root / "trips/manifest.json", {"sync": ["videos"]})
    (album / "lake.mov").touch()
    write_json(album / "manifest.json", {"title_photo": "fjord.jpg", "media": {"fjord.jpg": {"caption": "Fjord"}}})
    tree = inventory(root, owner)
    assert not tree.warnings
    assert {p.name for p, _ in tree.media()} == {"lake.mov", "secret.jpg"}
    assert next(n for n in tree.nodes if n["path"] == "trips/norway")["title_photo"] is None
    write_json(album / "manifest.json", {"sync": ["photos", "videos"]})
    assert len(list(inventory(root, owner).media())) == 3

    write_json(root / "trips/manifest.json", {"sync": []})
    (album / "manifest.json").write_text("this subtree must not be read")
    photo(root / "trips/loose.jpg")
    snapshot, files, warnings = scan(root, owner)
    assert not warnings and [p.name for p in files.values()] == ["secret.jpg"]
    assert {n["path"] for n in snapshot["nodes"]} == {"", "private", "private/family"}
    assert main(["tree", str(root)]) == 0
    assert "Excluded" in capsys.readouterr().out
    assert main(["estimate", str(root), "--video", "--sample", "0"]) == 0
    assert "0 videos" in capsys.readouterr().out
    assert main(["--root", str(root), "access", "share", "trips"]) == 1
    assert "excluded" in capsys.readouterr().err.lower()


def test_video_options_alone_do_not_select_videos(library):
    root, _, owner = library
    (root / "trips/norway/lake.mov").touch()
    write_json(root / "trips/manifest.json", {"video": {"quality": 19}})
    snap, files, _ = scan(root, owner)
    assert len(files) == 2 and "video" not in snap["site"]
    write_json(root / "trips/manifest.json", {"video": {"upload_mode": "disabled"}})
    with pytest.raises(LBXError, match="video.upload_mode"):
        inventory(root, owner)


def test_editor_can_exclude_and_restore_a_collection(library, monkeypatch, capsys):
    root, _, owner = library
    collection = root / "trips/manifest.json"
    before = read_json(collection)
    child = root / "trips/norway/manifest.json"
    unchanged = child.read_bytes()
    choices = iter(["none", "inherit"])

    def answer(label, *args):
        if label.startswith("Synchronize"):
            return next(choices)
        return "y" if label == "Save changes?" else ""

    monkeypatch.setattr("lbx.album.ask", answer)
    assert main(["album", str(collection.parent)]) == 0
    assert "prune" in capsys.readouterr().out
    assert read_json(collection) == before | {"sync": []}
    assert len(scan(root, owner)[1]) == 1
    assert main(["--root", str(root), "album", "trips"]) == 0
    assert read_json(collection) == before and child.read_bytes() == unchanged
    assert len(scan(root, owner)[1]) == 2
