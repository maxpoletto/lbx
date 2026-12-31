import pytest
from wcwidth import wcswidth

from conftest import photo
from lbx import profiles
from lbx.cli import main
from lbx.library import inventory
from lbx.progress import byte_size
from lbx.util import write_json


@pytest.mark.parametrize("args", [[], ["--summary"]])
def test_local_size_matches_final_inventory_without_opening_media(library, capsys, args):
    root, _, owner = library
    album = root / "trips/norway"
    write_json(
        root / "trips/manifest.json", {"sync": ["photos", "videos"], "hidden": True, "filter": ["exclude:skip*"]}
    )
    write_json(root / "private/manifest.json", {"sync": []})
    (album / "fjord.jpg").write_bytes(b"photo")
    (album / "duplicate.jpg").write_bytes(b"photo")
    (album / "clip.MOV").write_bytes(b"video")
    (album / "skip.mp4").write_bytes(b"filtered")
    (album / "notes.txt").write_text("ignored")
    (album / ".picasaoriginals").mkdir()
    (album / ".picasaoriginals/old.jpg").write_bytes(b"ignored")
    events = []
    inventory(root, owner, progress=events.append)
    assert events[-1].finished and events[-1].bytes_done == 15
    assert main(["tree", str(root), *args]) == 0
    assert capsys.readouterr().out.splitlines()[-2:] == [
        "Selected for sync · 2 photos (10 B) · 1 video (5 B)",
        "Total before deduplication · 15 B (15 bytes)",
    ]
    assert not profiles.cache_path(root).exists()


def test_local_tree_counts_filtered_files_and_inherited_access(library, capsys):
    root, owner_path, credentials = library
    credentials["access"]["inner"]["expires_at"] = 1
    credentials["access"]["guest"] = {"token": "guest-" + "x" * 32, "expires_at": 0}
    write_json(owner_path, credentials, private=True)
    write_json(root / "private/manifest.json", {"visibility": "private", "access": ["outer", "guest"]})
    write_json(root / "trips/manifest.json", {"filter": ["exclude:skip*"], "hidden": True})
    photo(root / "trips/norway/skip.jpg")
    photo(root / "trips/norway/twin.jpg")  # Same bytes still count twice.
    (root / "trips/山").mkdir()
    (root / "loose").mkdir()
    (root / "loose/not-decoded.jpg").write_bytes(b"no image data")
    assert main(["tree", str(root)]) == 0
    result = capsys.readouterr()
    assert not result.err
    lines = result.out.splitlines()
    total = sum(p.stat().st_size for p in root.rglob("*.jpg") if p.name != "skip.jpg")
    assert lines.pop() == f"Total before deduplication · {byte_size(total)} ({total:,} bytes)"
    assert lines.pop() == f"Selected for sync · 4 photos ({byte_size(total)}) · 0 videos (0 B)"
    assert [" ".join(line.split()) for line in lines] == [
        "Directory Photos Access",
        "./ 4 Public",
        "├── loose 1 Public",
        "├── private/ 1 Private · (guest [revoked] OR outer)",
        "│ └── family 1 Private · (guest [revoked] OR outer) AND inner [expired]",
        "└── trips/ 2 Hidden",
        "├── norway 2 Hidden",
        "└── 山 0 Hidden",
    ]
    assert all(wcswidth(row.split("Hidden")[0]) == lines[0].index("Access") for row in lines[-3:])
    assert "secret-" not in result.out and "guest-" not in result.out
    assert not profiles.cache_path(root).exists()


def test_published_tree_matches_master_until_local_edits(library, deployed, capsys):
    root, owner_path, _ = library
    _, repo, _ = deployed
    assert main(["tree", str(root)]) == 0
    local = capsys.readouterr().out
    write_json(root / "trips/manifest.json", {"hidden": True})
    assert main(["tree", str(root)]) == 0
    assert "Hidden" in capsys.readouterr().out
    owner_path.unlink()
    assert main(["tree", "--data", str(repo.data_dir)]) == 0
    published = capsys.readouterr().out
    assert published == "Server revision 1\n" + local.split("Selected for sync")[0]
    assert "Private · outer AND inner" in published
    assert "Hidden" not in published


def test_visibility_summary_matches_doctor_and_tracks_unsynced_changes(library, deployed, capsys):
    root, owner_path, _ = library
    _, repo, _ = deployed
    assert main(["tree", str(root), "--summary"]) == 0
    report = capsys.readouterr().out
    assert main(["doctor", str(root), "--no-progress"]) == 0
    assert report in capsys.readouterr().out
    write_json(root / "trips/manifest.json", {"hidden": True})
    assert main(["tree", "--summary", str(root)]) == 0
    assert "trips/ 0 / 0 0 / 0 1 / 1" in " ".join(capsys.readouterr().out.split())
    owner_path.unlink()
    assert main(["tree", "--data", str(repo.data_dir), "--summary"]) == 0
    assert capsys.readouterr().out == "Server revision 1\n" + report.split("Selected for sync")[0]


def test_tree_requires_exactly_one_directory(tmp_path, capsys):
    assert main(["tree"]) == 1
    with pytest.raises(SystemExit):
        main(["tree", "master", "--data", "server"])
    missing = tmp_path / "missing"
    assert main(["tree", "--data", str(missing)]) == 1
    assert not missing.exists()
    assert "Cannot use server database" in capsys.readouterr().err
