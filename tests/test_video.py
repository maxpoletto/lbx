import json
import shutil
import subprocess
from pathlib import Path

import pytest

from lbx import profiles, video
from lbx.cli import main
from lbx.library import inventory, scan
from lbx.util import write_json
from lbx.video_settings import VIDEO_DEFAULTS, video_settings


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
    assert report.out.startswith("Selected for sync · 2 photos")
    assert "0 videos (0 B)" in report.out.splitlines()[0]
    assert "\n\nVideo stats:\nVideo sync is off. Previewing all albums.\n" in report.out
    assert "3 videos · 2 albums · 2 unique originals" in report.out
    assert "Local inventory" not in report.out
    assert "9 bytes" in report.out and "00:25" in report.out
    assert "File types:" in report.out and "Largest" in report.out
    assert "Video codecs: hevc (2)" in report.out and "Audio codecs: aac (2)" in report.out
    assert "Resolutions: 1080×1920 (2)" in report.out and "Above 30 fps" in report.out
    assert "photo upload limit" not in report.out and "probed" not in report.out
    assert "Temporary upload space" not in report.out and "Suggested capacity" not in report.out
    assert "1080×1920  29.97 fps  hevc/aac" in report.out and "trips/norway/three.avi" in report.out
    assert not report.err
    assert not profiles.cache_path(root).exists()
    assert before == {p: p.stat().st_mtime_ns for p in root.rglob("*")}


def test_video_estimate_keeps_large_clips_in_the_summary(library, monkeypatch, capsys):
    root, _, _ = library
    with (root / "trips/norway/large.mov").open("wb") as clip:
        clip.truncate(256 * 1024 * 1024)
    monkeypatch.setattr(video, "run_tool", lambda *args, **kwargs: json.dumps(metadata("90")))
    monkeypatch.setattr(video, "encode_clip", lambda *args: (1024, 2))
    assert main(["estimate", str(root), "--video", "--no-progress"]) == 0
    report = capsys.readouterr()
    assert not report.err
    assert "Unique video originals: 256.0 MiB" in report.out
    assert "Duration: 01:30" in report.out.splitlines()
    assert "Video codecs: hevc (1)\nAudio codecs: aac (1)\nResolutions: 1080×1920 (1)\n" in report.out
    assert "Estimated playback MP4s:" in report.out
    assert "Estimated serial conversion time: ~00:18" in report.out
    assert "Temporary upload space: ~9.0 KiB" in report.out
    assert "Suggested capacity with upload space and 20% extra: ~21.6 KiB" in report.out
    assert "JPEG preview" in report.out
    assert "Excludes photos" not in report.out and "posters" not in report.out
    for detail in ("128 MiB", "File types:", "Largest", "Above 30 fps", "large.mov"):
        assert detail not in report.out


def test_video_tools_are_optional(library, monkeypatch, capsys):
    root, _, _ = library
    monkeypatch.setenv("PATH", "")
    args = ["estimate", str(root), "--video", "--sample", "0"]
    assert main(args) == 0
    assert "Video stats:\n0 videos · 0 albums · 0 unique originals" in capsys.readouterr().out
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
    monkeypatch.setattr(video, "encode_clip", lambda *args: (2048, 1))
    assert main(["estimate", str(root), "--video"]) == 1
    report = capsys.readouterr()
    assert "00:10" in report.out and "1 of 4" in report.out
    assert "Video codecs: hevc (1)" in report.out
    assert "Partial" in report.out and "2,048 bytes" in report.out
    for text in ("broken.mp4", "bad header", "audio.avi", "unknown.mpg"):
        assert text in report.err


def test_video_estimate_marks_duration_unavailable_when_all_probes_fail(library, monkeypatch, capsys):
    root, _, _ = library
    (root / "trips/norway/broken.mov").touch()
    monkeypatch.setattr(video, "run_tool", lambda *args, **kwargs: "{}")
    assert main(["estimate", str(root), "--video"]) == 1
    report = capsys.readouterr()
    assert "Duration: unavailable" in report.out and "0 of 1" in report.out
    assert "codecs:" not in report.out and "Resolutions:" not in report.out
    assert "broken.mov" in report.err and "Estimated playback" not in report.out


@pytest.mark.parametrize("verbose", [False, True])
def test_video_estimate_weights_rates_by_duration(library, monkeypatch, capsys, verbose):
    root, _, _ = library
    clips = []
    for index, seconds in enumerate((2, 100, 60, 5)):
        path = root / "trips/norway" / f"{index}.mp4"
        path.write_bytes(bytes(index + 1))
        clips.append(video.Video(path, path.stat(), seconds, 320 * (index + 1), 240, "h264", "none", 30))
    monkeypatch.setattr(
        video, "video_inventory", lambda *args, **kw: ([(clip, [VIDEO_DEFAULTS]) for clip in clips], [])
    )
    runs = []

    def encode(clip, encoder, output, settings):
        runs.append((clip, encoder, output))
        output.write_bytes(b"temporary")
        return (1000 if clip == clips[1] else 2000), 2

    monkeypatch.setattr(video, "encode_clip", encode)
    args = ["estimate", str(root), "--video", "--sample", "2"]
    if verbose:
        args.append("-v")
    assert main(args) == 0
    assert [clip for clip, _, _ in runs] == [clips[1], clips[2]]
    assert all(enc == "libx264" and not path.exists() for _, enc, path in runs)
    out = capsys.readouterr().out
    # The two 10-second samples represent 102 and 65 seconds of source footage.
    assert "23,200 bytes" in out and "sampled 2 of 4" in out
    assert "Estimated serial conversion time: ~00:34" in out
    # The largest projection is 60 s at 200 bytes/s, not 100 s at 100 bytes/s.
    assert "Temporary upload space: ~11.7 KiB" in out
    if verbose:
        assert "20.0 s of video in 4.00 s · 5.00× real time" in out
    else:
        assert "× real time" not in out


@pytest.mark.parametrize(
    "backups,temporary,capacity",
    [((), "10.0", "42.0"), ((1,), "24.0", "87.6"), ((0, 1, 2), "128.0", "414.0")],
)
def test_video_capacity_stages_one_full_file_under_the_selected_backup_policy(
    library, monkeypatch, capsys, backups, temporary, capacity
):
    root, _, _ = library
    mib = 1024 * 1024
    for index, size in enumerate((40, 24, 128)):
        album = root / str(index)
        album.mkdir()
        mode = "original" if index in backups else "display"
        write_json(album / "manifest.json", {"sync": ["videos"], "video": {"upload_mode": mode}})
        with (album / "test.mov").open("wb") as stream:
            stream.truncate(size * mib)

    def probe(path, stat):
        index = int(path.parent.name)
        return video.Video(path, stat, (40, 30, 30)[index], 320 * (index + 1), 240, "h264", "none", 30)

    def encode(clip, encoder, output, settings):
        # The middle clip represents 100 seconds. The longest clip is unsampled.
        assert clip.path.parent.name == "1"
        return 5 * mib // 2, 1

    monkeypatch.setattr(video, "probe", probe)
    monkeypatch.setattr(video, "encode_clip", encode)
    assert main(["estimate", str(root), "--video", "--sample", "1"]) == 0
    report = capsys.readouterr().out
    assert "Estimated playback MP4s: ~25.0 MiB" in report
    assert f"Temporary upload space: ~{temporary} MiB" in report
    assert f"Suggested capacity with upload space and 20% extra: ~{capacity} MiB" in report
    assert main(["estimate", str(root), "--video", "--s3", "--sample", "1"]) == 0
    report = capsys.readouterr().out
    stored = 25 + sum((40, 24, 128)[index] for index in backups)
    assert f"S3: ~{stored}.0 MiB" in report
    assert f"Server disk: ~{temporary} MiB" in report


@pytest.mark.parametrize("hardware_available", [False, True])
def test_benchmark_compares_the_same_excerpts_when_hardware_is_available(
    library, monkeypatch, capsys, hardware_available
):
    root, _, _ = library
    source = root / "trips/norway/walk.mp4"
    source.write_bytes(b"original")
    monkeypatch.setattr(video.sys, "platform", "darwin")
    calls = []

    def run(command, **options):
        if command[0] == "ffprobe":
            info = metadata("24" if Path(command[-1]) == source else "10")
            info["streams"][1]["codec_name"] = "h264"
            return json.dumps(info)
        calls.append(command)
        hardware = "h264_videotoolbox" in command
        if hardware and not hardware_available:
            raise video.ClipError("hardware unavailable")
        Path(command[-1]).write_bytes(b"movie" * (2 if hardware else 1))
        return ""

    monkeypatch.setattr(video, "run_tool", run)
    args = ["benchmark", str(root), "--video", "--sample", "1"]
    assert main(args) == 0
    assert len(calls) == 2 and "libx264" in calls[0] and "h264_videotoolbox" in calls[1]
    for cmd in calls:
        assert cmd[cmd.index("-i") + 1] == str(source)
        assert float(cmd[cmd.index("-ss") + 1]) == 7
        assert float(cmd[cmd.index("-t") + 1]) == 10
        assert not Path(cmd[-1]).exists()
    assert source.read_bytes() == b"original"
    report = capsys.readouterr()
    assert "libx264" in report.out and "× real time" in report.out
    assert "Temporary upload space: ~12 B" in report.out
    if hardware_available:
        assert "Temporary upload space: ~24 B" in report.out
        assert report.out.count("Suggested capacity") == 2
    else:
        assert "hardware unavailable" in report.err
        assert report.out.count("Suggested capacity") == 1
    assert main([*args, "--sample", "0"]) == 1
    assert main(["estimate", str(root), "--video", "--sample", "-1"]) == 1
    with pytest.raises(SystemExit):
        main([*args, "--jobs", "2"])


def test_failed_encode_does_not_leave_files_or_estimate(library, monkeypatch, capsys):
    root, _, _ = library
    source = root / "trips/norway/test.mov"
    source.write_bytes(b"master")
    outputs = []

    def fail(cmd, **kwargs):
        if cmd[0] == "ffprobe":
            return json.dumps(metadata())
        outputs.append(Path(cmd[-1]))
        outputs[-1].write_bytes(b"partial")
        raise video.ClipError("encoder error")

    monkeypatch.setattr(video, "run_tool", fail)
    assert main(["estimate", str(root), "--video"]) == 1
    assert len(outputs) == 1 and not outputs[0].exists()
    report = capsys.readouterr()
    assert "test.mov" in report.err and "encoder error" in report.err
    assert "Estimated playback" not in report.out


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="FFmpeg tools unavailable")
def test_real_playback_sample(tmp_path):
    path = tmp_path / "short clip.avi"
    output = tmp_path / "playback.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x240:rate=60:duration=1",
            "-f",
            "lavfi",
            "-i",
            "sine=duration=1",
            "-c:v",
            "mpeg4",
            "-c:a",
            "pcm_s16le",
            str(path),
        ],
        check=True,
    )
    clip = video.probe(path, path.stat())
    assert clip.codec == "mpeg4" and clip.fps == 60
    size, elapsed = video.encode_clip(clip, "libx264", output)
    assert size == output.stat().st_size and elapsed > 0
    result = video.probe(output, output.stat())
    assert result.codec == "h264" and result.audio == "aac" and result.fps <= 30
    assert result.resolution == "320×240"
    data = output.read_bytes()
    assert data.index(b"moov") < data.index(b"mdat")


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="FFmpeg tools unavailable")
def test_full_conversion_and_poster(tmp_path):
    from PIL import Image

    path = tmp_path / "long.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=640x360:duration=11:rate=24",
            "-metadata",
            "creation_time=2019-02-01T12:34:56Z",
            "-metadata",
            "location=+45.0+003.0/",
            "-c:v",
            "mpeg4",
            str(path),
        ],
        check=True,
    )
    clip = video.probe(path, path.stat())
    assert clip.taken == "2019-02-01T12:34:56"
    output = tmp_path / "playback.mp4"
    poster = tmp_path / "poster.jpg"
    settings = video_settings({"video": {"max_resolution": 270, "max_fps": 20}})
    times = []
    video.convert(clip, settings, output, on_time=times.append)
    result = video.probe(output, output.stat())
    assert result.resolution == "480×270" and result.fps <= 20
    assert result.audio == "none" and result.seconds == pytest.approx(11, abs=0.1)
    assert result.taken is None and b"location" not in output.read_bytes()
    assert times and max(times) > 9
    video.poster(clip, settings, poster, 10)
    with Image.open(poster) as image:
        assert image.size == (480, 270)
        assert image.format == "JPEG"


@pytest.mark.parametrize(
    "settings",
    [
        None,
        {"unknown": 1},
        {"upload_mode": "bad"},
        {"max_resolution": 0},
        {"max_fps": True},
        {"quality": 60},
        {"encoder": "typo"},
    ],
)
def test_reject_invalid_video_settings(settings):
    from lbx.library import validate_site
    from lbx.util import LBXError

    with pytest.raises(LBXError, match="video"):
        validate_site({"name": "gallery", "video": settings})


def test_video_scan_caches_probes_and_keeps_photo_estimates_separate(library, monkeypatch):
    from lbx.util import LBXError, read_json

    root, _, credentials = library
    master = root / "manifest.json"
    write_json(master, dict(read_json(master), sync=["photos", "videos"]))
    clip = root / "trips/norway/view.MOV"
    clip.write_bytes(b"clip")
    manifest = clip.parent / "manifest.json"
    write_json(manifest, {"highlight_photo": clip.name, "media": {clip.name: {"caption": "Water", "poster_time": 1}}})
    probes = []

    def probe(path, stat):
        probes.append(path)
        return video.parse_probe(json.dumps(metadata()), path, stat)

    monkeypatch.setattr(video, "probe", probe)
    tree = inventory(root, credentials)
    assert len(list(tree.photos())) == 2 and len(tree.videos) == 1
    snapshot, files, warnings = scan(root, credentials)
    assert not warnings and len(files) == 3 and probes == [clip]
    item = next(item for item in snapshot["media"] if "video" in item)
    assert item["caption"] == "Water" and item["tags"] == ["travel"]
    assert item["video"]["seconds"] == 12.5 and item["video"]["poster_time"] == 1
    assert scan(root, credentials)[0] == snapshot and probes == [clip]
    write_json(manifest, {"media": {clip.name: {"poster_time": 14}}})
    with pytest.raises(LBXError, match="poster_time"):
        scan(root, credentials)
    (root / "loose.mp4").touch()
    with pytest.raises(LBXError, match="leaf album"):
        inventory(root, credentials)


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="FFmpeg tools unavailable")
def test_anamorphic_video_and_poster_keep_display_proportions(tmp_path):
    from PIL import Image

    path = tmp_path / "pal.mpg"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=720x576:duration=1:rate=25",
            "-aspect",
            "4:3",
            "-c:v",
            "mpeg2video",
            str(path),
        ],
        check=True,
    )
    clip = video.probe(path, path.stat())
    output, image = tmp_path / "play.mp4", tmp_path / "frame.jpg"
    video.poster(clip, video.VIDEO_DEFAULTS, image, 0.1)
    with Image.open(image) as frame:
        assert frame.size == (720, 540)
    video.convert(clip, video.VIDEO_DEFAULTS, output)
    assert video.probe(output, output.stat()).resolution == "720×540"


def test_video_inheritance_and_validation(library):
    from lbx.util import LBXError, read_json

    root, _, credentials = library
    collection = root / "trips/manifest.json"
    album = root / "trips/norway/manifest.json"
    clip = album.parent / "lake.mov"
    clip.touch()
    write_json(
        root / "manifest.json",
        dict(read_json(root / "manifest.json"), sync=["photos", "videos"], video={"quality": 18}),
    )
    write_json(collection, {"sync": ["photos"], "video": {"max_resolution": 720}})
    write_json(album, {"title_photo": clip.name, "media": {clip.name: {"caption": "Lake"}}})
    tree = inventory(root, credentials)
    assert not tree.videos and not tree.warnings
    assert next(n for n in tree.nodes if n["path"] == "trips/norway")["title_photo"] is None
    write_json(album, dict(read_json(album), sync=["photos", "videos"]))
    tree = inventory(root, credentials)
    node = next(n for n in tree.nodes if n["path"] == "trips/norway")
    assert node["title_photo"] == clip.name
    assert node["video"]["quality"] == 18 and node["video"]["max_resolution"] == 720
    assert node["video"]["upload_mode"] == "display"
    write_json(collection, {"video": {"max_fps": False}})
    write_json(album, {"video": None})
    with pytest.raises(LBXError) as exc:
        inventory(root, credentials)
    assert str(collection) in str(exc.value) and str(album) in str(exc.value)


def test_video_planning_follows_the_active_albums_and_counts_playback_variants(library, monkeypatch, capsys):
    root, _, _ = library
    paths = [root / "trips/norway/lake.mov", root / "private/family/same.mov", root / "private/friends/same.mp4"]
    for path in paths:
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"one clip")
    (root / "trips/other").mkdir()
    (root / "trips/other/excluded.mov").write_bytes(b"not enabled")
    write_json(paths[0].parent / "manifest.json", {"sync": ["videos"], "video": {"max_resolution": 360}})
    probes, trials = [], []

    def probe(path, stat):
        probes.append(path)
        return video.Video(path, stat, 10, 1280, 720, "h264", "none", 24)

    def sample(clip, encoder, output, settings):
        trials.append((encoder, settings["max_resolution"], settings["quality"]))
        return 1000, 1

    monkeypatch.setattr(video, "probe", probe)
    monkeypatch.setattr(video, "encode_clip", sample)
    args = ["estimate", str(root), "--video"]
    assert main(args) == 0
    assert probes == [paths[0]] and trials == [("libx264", 360, 22)]
    assert "1 video · 1 album" in capsys.readouterr().out

    write_json(root / "private/manifest.json", {"sync": ["videos"], "video": {"quality": 19, "max_resolution": 720}})
    write_json(paths[1].parent / "manifest.json", {"video": {"upload_mode": "original"}})
    trials.clear()
    probes.clear()
    assert main(args) == 0
    report = capsys.readouterr().out
    assert "3 videos · 3 albums · 1 unique original" in report
    assert "Video codecs: h264 (1)\nAudio codecs: none (1)\nResolutions: 1280×720 (1)\n" in report
    assert len(probes) == 1
    assert sorted(trials) == [("libx264", 360, 22), ("libx264", 720, 19)]
    assert "2,000 bytes" in report and "2,008 bytes" in report
    assert "Temporary upload space: ~1000 B" in report
    assert "Suggested capacity with upload space and 20% extra: ~3.5 KiB" in report

    write_json(paths[0].parent / "manifest.json", {"sync": ["photos"]})
    write_json(root / "private/manifest.json", {"sync": ["photos"]})
    write_json(paths[1].parent / "manifest.json", {})
    assert main(args) == 0
    assert "0 videos" in capsys.readouterr().out and len(probes) == 1
