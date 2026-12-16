from pathlib import Path

import pytest

from conftest import photo
from lbx.cli import initialize, main
from lbx.util import write_json


def test_visibility_counts_effective_settings_and_included_files(library, capsys):
    root, _, _ = library
    # One disabled ancestor hides both albums, even with a local override.
    write_json(root / "2002/manifest.json", {"enabled": False, "visibility": "private", "access": ["outer"]})
    write_json(root / "2002/winter/ski/manifest.json", {"enabled": True})
    photo(root / "2002/winter/ski/a.jpg")
    photo(root / "2002/winter/ski/b.jpg")  # Identical bytes still count twice.
    (root / "2002/summer").mkdir()
    # Keep one public album and add a private branch with a filename filter.
    write_json(
        root / "trips/asia/manifest.json",
        {
            "visibility": "private",
            "access": ["outer"],
            "filter": ["exclude:skip*"],
        },
    )
    photo(root / "trips/asia/tokyo/train.jpg")
    photo(root / "trips/asia/tokyo/skip.jpg")
    photo(root / "portraits/group.jpg")

    assert main(["doctor", str(root), "--visibility-only", "--no-progress"]) == 0
    quick = capsys.readouterr()
    assert not quick.err
    rows = [" ".join(line.split()) for line in quick.out.splitlines()]
    assert rows == [
        "Visibility by collection (albums / photos)",
        "Collection Public Private Disabled",
        "(root) 1 / 1 0 / 0 0 / 0",
        "2002/ 0 / 0 0 / 0 2 / 2",
        "private/ 0 / 0 1 / 1 0 / 0",
        "trips/ 1 / 1 1 / 1 0 / 0",
        "Total 2 / 2 2 / 2 2 / 2",
        "Sync includes disabled albums. The gallery hides them from everyone.",
    ]
    assert main(["doctor", str(root), "--verify-images"]) == 0
    full = capsys.readouterr()
    assert quick.out in full.out
    assert "6 photographs, 2 unique sources" in full.out
    assert "Hashing" in full.err and "Verifying" in full.err


def test_visibility_only_skips_photo_contents_and_cache(library, monkeypatch, capsys):
    root, _, _ = library
    cache = root / ".lbx/hash-cache.json"
    original = Path.open

    def checked_open(path, *args, **kwargs):
        assert path != cache and path.suffix != ".jpg"
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", checked_open)
    assert main(["doctor", str(root), "--visibility-only"]) == 0
    output = capsys.readouterr()
    assert "Inventory" in output.err and "Hashing" not in output.err
    assert "Library valid" not in output.out
    assert main(["tree", str(root), "--summary"]) == 0
    assert capsys.readouterr().out == output.out
    assert not cache.exists()

    write_json(root / "trips/manifest.json", {"visibility": "private", "access": ["unknown"]})
    assert main(["doctor", str(root), "--visibility-only"]) == 1
    error = capsys.readouterr()
    assert "unknown access labels" in error.err and "Total" not in error.out


def test_visibility_in_empty_library_and_conflicting_checks(tmp_path, capsys):
    root = tmp_path / "empty"
    initialize(root)
    assert main(["doctor", str(root), "--visibility-only"]) == 0
    assert "Total 0 / 0 0 / 0 0 / 0" in " ".join(capsys.readouterr().out.split())
    with pytest.raises(SystemExit) as caught:
        main(["doctor", str(root), "--visibility-only", "--verify-images"])
    assert caught.value.code == 2
