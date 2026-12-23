import json
import subprocess

import pytest

from lbx import profiles
from lbx.cli import main
from lbx.library import inventory, scan
from lbx.util import write_json


def test_video_inventory_is_opt_in_and_respects_album_filters(library):
    root, _, credentials = library
    mixed = root / "trips/norway"
    videos = root / "movies"
    videos.mkdir()
    for file in ("one.MOV", "two.mp4", "skip.avi", ".hidden.mp4"):
        (mixed / file).write_bytes(b"video")
    (videos / "three.MPG").write_bytes(b"movie")
    (root / "trips/loose.mp4").touch()
    write_json(root / "trips/manifest.json", {"filter": ["exclude:skip*"]})
    tree = inventory(root, credentials, include_videos=True)
    assert {p.name for p, _ in tree.videos} == {"one.MOV", "two.mp4", "three.MPG"}
    assert len(list(tree.photos())) == 2
    assert len(tree.warnings) == 1 and "loose.mp4" in tree.warnings[0]
    snapshot, files, warnings = scan(root, credentials, cache=False)
    assert len(snapshot["media"]) == len(files) == 2
    assert any("three.MPG" in warning for warning in warnings)


def metadata(seconds="12.5"):
    return {
        "format": {"duration": seconds},
        "streams": [
            {"codec_type": "video", "codec_name": "mjpeg", "disposition": {"attached_pic": 1}},
            {
                "codec_type": "video",
                "codec_name": "hevc",
                "width": 1920,
                "height": 1080,
                "side_data_list": [{"rotation": -90}],
                "avg_frame_rate": "30000/1001",
            },
            {"codec_type": "audio", "codec_name": "aac"},
        ],
    }


def test_video_inventory_reports_unique_clips_without_writes(library, monkeypatch, capsys):
    root, _, _ = library
    (root / "trips/norway/one.MOV").write_bytes(b"same")
    (root / "private/family/two.MOV").write_bytes(b"same")
    (root / "trips/norway/three.avi").write_bytes(b"three")
    calls = []

    def probe(cmd, **options):
        assert cmd[0] == "ffprobe"
        calls.append(cmd[-1])
        return subprocess.CompletedProcess(cmd, 0, json.dumps(metadata()), "")

    monkeypatch.setattr(subprocess, "run", probe)
    monkeypatch.setattr("lbx.cli.Client.request", lambda *a, **kw: pytest.fail("unexpected server request"))
    before = {p: p.stat().st_mtime_ns for p in root.rglob("*")}
    assert main(["estimate", str(root), "--video", "--sample", "0", "--verbose", "--no-progress"]) == 0
    report = capsys.readouterr()
    assert len(calls) == 2
    assert "3 videos" in report.out and "2 albums" in report.out and "2 unique" in report.out
    assert "9 bytes" in report.out and "00:25" in report.out
    assert "1080×1920" in report.out and "29.97 fps" in report.out
    assert "hevc" in report.out and "aac" in report.out and "trips/norway/three.avi" in report.out
    assert not report.err
    assert not profiles.cache_path(root).exists()
    assert before == {p: p.stat().st_mtime_ns for p in root.rglob("*")}


def test_video_tools_are_optional(library, monkeypatch, capsys):
    root, _, _ = library
    monkeypatch.setenv("PATH", "")
    args = ["estimate", str(root), "--video", "--sample", "0"]
    assert main(args) == 0
    assert "0 videos" in capsys.readouterr().out
    (root / "trips/norway/sample.mp4").touch()
    assert main(args) == 1
    assert "ffprobe" in capsys.readouterr().err
    assert main(["estimate", str(root)]) == 0
    assert "2 photographs" in capsys.readouterr().out


def test_probe_errors_are_collected(library, monkeypatch, capsys):
    root, _, _ = library
    for i, name in enumerate(("ok.mov", "broken.mp4", "audio.avi", "unknown.mpg")):
        (root / "trips/norway" / name).write_bytes(bytes(i))

    def probe(cmd, **options):
        path = str(cmd[-1])
        if path.endswith("broken.mp4"):
            return subprocess.CompletedProcess(cmd, 1, "", "bad header")
        info = metadata("N/A" if path.endswith("unknown.mpg") else "10")
        if path.endswith("audio.avi"):
            info["streams"] = info["streams"][-1:]
        return subprocess.CompletedProcess(cmd, 0, json.dumps(info), "")

    monkeypatch.setattr(subprocess, "run", probe)
    assert main(["estimate", str(root), "--video", "--sample", "0"]) == 1
    report = capsys.readouterr()
    assert "00:10" in report.out and "1 of 4" in report.out
    for text in ("broken.mp4", "bad header", "audio.avi", "unknown.mpg"):
        assert text in report.err
