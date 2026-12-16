import pytest
from wcwidth import wcswidth

from conftest import photo
from lbx.cli import main
from lbx.util import write_json


def test_local_tree_counts_filtered_files_and_inherited_access(library, capsys):
    root, owner_path, credentials = library
    credentials["access"]["inner"]["expires_at"] = 1
    credentials["access"]["guest"] = {"token": "guest-" + "x" * 32, "expires_at": 0}
    write_json(owner_path, credentials, private=True)
    write_json(root / "private/manifest.json", {"visibility": "private", "access": ["outer", "guest"]})
    write_json(root / "trips/manifest.json", {"filter": ["exclude:skip*"], "enabled": False})
    photo(root / "trips/norway/skip.jpg")
    photo(root / "trips/norway/twin.jpg")  # Same bytes still count twice.
    (root / "trips/山").mkdir()
    (root / "loose").mkdir()
    (root / "loose/not-decoded.jpg").write_bytes(b"no image data")
    assert main(["tree", str(root)]) == 0
    result = capsys.readouterr()
    assert not result.err
    lines = result.out.splitlines()
    assert [" ".join(line.split()) for line in lines] == [
        "Directory Photos Access",
        "./ 4 Public",
        "├── loose 1 Public",
        "├── private/ 1 Private · (guest [revoked] OR outer)",
        "│ └── family 1 Private · (guest [revoked] OR outer) AND inner [expired]",
        "└── trips/ 2 Disabled",
        "├── norway 2 Disabled",
        "└── 山 0 Disabled",
    ]
    assert all(wcswidth(row.split("Disabled")[0]) == lines[0].index("Access") for row in lines[-3:])
    assert "secret-" not in result.out and "guest-" not in result.out
    assert not (root / ".lbx/hash-cache.json").exists()


def test_published_tree_matches_master_until_local_edits(library, deployed, capsys):
    root, owner_path, _ = library
    _, repo, _ = deployed
    assert main(["tree", str(root)]) == 0
    local = capsys.readouterr().out
    write_json(root / "trips/manifest.json", {"enabled": False})
    assert main(["tree", str(root)]) == 0
    assert "Disabled" in capsys.readouterr().out
    owner_path.unlink()
    assert main(["tree", "--data", str(repo.data_dir)]) == 0
    published = capsys.readouterr().out
    assert published == "Server revision 1\n" + local
    assert "Private · outer AND inner" in published
    assert "Disabled" not in published


def test_visibility_summary_matches_doctor_and_tracks_unsynced_changes(library, deployed, capsys):
    root, owner_path, _ = library
    _, repo, _ = deployed
    assert main(["doctor", str(root), "--visibility-only", "--no-progress"]) == 0
    report = capsys.readouterr().out
    assert main(["tree", str(root), "--summary"]) == 0
    assert capsys.readouterr().out == report
    write_json(root / "trips/manifest.json", {"enabled": False})
    assert main(["tree", "--summary", str(root)]) == 0
    assert "trips/ 0 / 0 0 / 0 1 / 1" in " ".join(capsys.readouterr().out.split())
    owner_path.unlink()
    assert main(["tree", "--data", str(repo.data_dir), "--summary"]) == 0
    assert capsys.readouterr().out == "Server revision 1\n" + report


def test_tree_requires_exactly_one_directory(tmp_path, capsys):
    with pytest.raises(SystemExit):
        main(["tree"])
    with pytest.raises(SystemExit):
        main(["tree", "master", "--data", "server"])
    missing = tmp_path / "missing"
    assert main(["tree", "--data", str(missing)]) == 1
    assert not missing.exists()
    assert "Cannot use server database" in capsys.readouterr().err
