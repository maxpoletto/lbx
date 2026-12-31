import hashlib
import io
import os
import shutil
import subprocess

import pytest

from conftest import OWNER_KEY, run_browser_test
from lbx.db import Conflict
from lbx.library import scan
from lbx.util import LBXError, read_json, write_json
from lbx.video import Video
from lbx.video_settings import asset_keys

AUTH = {"Authorization": "Bearer " + OWNER_KEY}
MP4 = b"\x00\x00\x00\x20ftypisom" + bytes(20) + b"\x00\x00\x00\x08moov\x00\x00\x00\x09mdat1"
SHA = hashlib.sha256(MP4).hexdigest()
RECIPE = "d" * 64


def test_chunk_resume_and_validation(deployed):
    app, repo, _ = deployed
    client = app.test_client()
    url = "/_/api/v1/videos/" + SHA
    args = f"?size={len(MP4)}&playback={RECIPE}&offset="
    assert client.get(url).status_code == client.put(url).status_code == 401
    assert client.get(url, headers=AUTH).json == {"offset": 0}

    def send(offset, data):
        return client.put(url + args + str(offset), data=data, headers=AUTH)

    assert send(1, b"x").status_code == 409
    assert send(0, MP4[:5]).json == {"offset": 5}
    assert send(0, b"x").status_code == 409
    assert client.get(url, headers=AUTH).json == {"offset": 5}
    assert send(5, MP4).status_code == 400
    assert send(5, bytes(len(MP4) - 5)).status_code == 400
    assert client.get(url, headers=AUTH).json == {"offset": 0}
    assert send(0, MP4[:8]).status_code == 200
    assert send(8, MP4[8:]).json["stored"] == SHA
    assert repo.state()["revision"] == 1
    bad = b"this is not a movie"
    bad_url = "/_/api/v1/videos/" + hashlib.sha256(bad).hexdigest()
    assert (
        client.put(bad_url + f"?size={len(bad)}&playback={RECIPE}&offset=0", data=bad, headers=AUTH).status_code == 400
    )
    assert client.get("/_/api/v1/videos/not-a-hash", headers=AUTH).status_code == 400


def configure(root, *, videos=True, **settings):
    manifest = root / "manifest.json"
    write_json(manifest, dict(read_json(manifest), sync=["photos", "videos"] if videos else ["photos"], video=settings))


@pytest.fixture
def movie(library, monkeypatch):
    root, _, _ = library
    path = root / "trips/norway/sea.mov"
    path.write_bytes(b"master footage")
    configure(root)

    def probe(path, stat):
        return Video(path, stat, 12.0, 480, 320, "h264", "none", 24.0, "2013-02-04T10:01:00")

    monkeypatch.setattr("lbx.video.probe", probe)
    return path


def test_snapshot_requires_distinct_complete_assets(deployed, library, movie):
    app, repo, _ = deployed
    root, _, owner = library
    snap, _, _ = scan(root, owner)
    item = next(item for item in snap["media"] if "video" in item)
    keys = asset_keys(item["source_hash"], snap["site"]["video"], 1.2)
    assert set(repo.plan(snap)["video_uploads"]) == set(keys.values())
    with pytest.raises(Conflict, match="incomplete"):
        repo.commit(snap, 1)
    poster = (movie.parent / "fjord.jpg").read_bytes()
    poster_hash = hashlib.sha256(poster).hexdigest()
    repo.upload(poster_hash, io.BytesIO(poster), len(poster), poster=keys["poster"])
    assert repo.plan(snap)["video_uploads"] == [keys["playback"]]
    client = app.test_client()
    url = f"/_/api/v1/videos/{SHA}?playback={keys['playback']}&offset=0&size={len(MP4)}"
    assert client.put(url, data=MP4, headers=AUTH).status_code == 200
    assert repo.commit(snap, 1)["revision"] == 2
    assert repo.plan(snap)["unchanged"]
    with repo.connect() as db:
        assert db.execute("SELECT playback_hash FROM videos").fetchone()[0] == SHA
    from lbx.audit import audit

    audit(repo.data_dir, purge=True, include_sources=True)
    assert repo.plan(snap)["unchanged"]
    item.pop("video")
    item["source_hash"] = SHA
    with pytest.raises(LBXError, match="video"):
        repo.commit(snap, 2)


@pytest.mark.parametrize("override", [None, "private", "private/family"])
def test_estimate_counts_the_originals_requested_by_sync(deployed, library, movie, monkeypatch, capsys, override):
    from lbx.cli import main
    from lbx.progress import byte_size

    _, repo, _ = deployed
    root, _, owner = library
    configure(root, upload_mode="original")
    album = root / "private/family"
    other = album / "second.mov"
    other.write_bytes(b"second clip")
    # One album requesting the shared original is enough to back it up.
    (album / "also.mov").write_bytes(movie.read_bytes())
    manifest = album / "manifest.json"
    write_json(manifest, dict(read_json(manifest), video={"max_resolution": 720}))
    if override:
        manifest = root / override / "manifest.json"
        data = read_json(manifest)
        data.setdefault("video", {})["upload_mode"] = "display"
        write_json(manifest, data)

    snapshot, files, _ = scan(root, owner, cache=False)
    requests = repo.plan(snapshot)["video_uploads"]
    backups = files.keys() & set(requests)
    assert len(backups) == (1 if override else 2)
    backup_bytes = sum(files[key].stat().st_size for key in backups)
    assert backup_bytes == movie.stat().st_size + (0 if override else other.stat().st_size)

    monkeypatch.setattr("lbx.video.encode_clip", lambda *args: (100, 1))
    assert main(["estimate", str(root), "--video", "--no-progress"]) == 0
    report = capsys.readouterr().out
    # Three playback variants, each 12 seconds at 10 bytes/s, for two originals.
    assert "2 playback configurations" in report
    assert f"({360 + backup_bytes} bytes)" in report
    capacity = byte_size((360 + backup_bytes + 120) * 1.2)
    assert f"Suggested capacity with upload space and 20% extra: ~{capacity}" in report
    if override:
        assert "Display only: 1 unique original (11 B) · private/family" in report


@pytest.fixture
def local_encoder(movie, monkeypatch):
    calls = []

    def fake_convert(clip, settings, output, *, on_time):
        on_time(clip.seconds / 2)
        output.write_bytes(MP4)
        calls.append("playback")

    def fake_poster(clip, settings, output, seconds):
        from PIL import Image

        Image.new("RGB", (480, 320), (int(seconds), 0, 0)).save(output)
        calls.append("poster")

    monkeypatch.setattr("lbx.video.convert", fake_convert)
    monkeypatch.setattr("lbx.video.poster", fake_poster)
    return calls


def test_incremental_video_sync(deployed, library, movie, local_encoder, monkeypatch, capsys):
    from conftest import connect_to_test_server
    from lbx.cli import main
    from lbx.images import source_key

    app, repo, _ = deployed
    root, _, _ = library
    other = root / "private/family/also.mov"
    other.write_bytes(movie.read_bytes())
    master = hashlib.sha256(movie.read_bytes()).hexdigest()
    calls = connect_to_test_server(monkeypatch, app)
    args = ["sync", str(root)]
    assert main([*args, "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "2 videos" in out and "1 public" in out and "1 private" in out
    assert not local_encoder and calls == ["sync/negotiate"]
    assert main([*args, "--prune"]) == 0
    assert not local_encoder and calls == ["sync/negotiate"] * 2
    assert "Preview only" in capsys.readouterr().out
    assert main(args) == 0
    assert sorted(local_encoder) == ["playback", "poster"]
    assert repo.storage.exists(source_key(SHA)) and not repo.storage.exists(source_key(master))
    calls.clear()
    assert main(args) == 0 and calls == ["sync/negotiate"]
    assert repo.state()["revision"] == 2
    configure(root, upload_mode="original")
    assert main(args) == 0
    assert repo.storage.exists(source_key(master)) and len(local_encoder) == 2
    write_json(movie.parent / "manifest.json", {"media": {movie.name: {"poster_time": 4}}})
    assert main(args) == 0 and local_encoder[-1] == "poster" and len(local_encoder) == 3
    configure(root, quality=25)
    assert main(args) == 0 and len(local_encoder) == 4 and local_encoder[-1] == "playback"
    configure(root, videos=False)
    assert main(args) == 1
    assert main([*args, "--prune", "--apply"]) == 0
    with repo.connect() as db:
        assert not db.execute("SELECT * FROM videos").fetchall()


def test_interrupted_video_sync_reuses_mp4_and_resumes_at_offset(deployed, library, local_encoder, monkeypatch, capsys):
    from conftest import connect_to_test_server
    from lbx.cli import main

    app, repo, _ = deployed
    root, _, _ = library
    args = ["sync", str(root)]
    monkeypatch.setattr("lbx.video_upload.CHUNK_BYTES", 16)

    def interrupt(payload):
        if payload == MP4[:16]:
            raise OSError("lost connection")

    connect_to_test_server(monkeypatch, app, after_upload=interrupt)
    assert main(args) == 1
    assert "lost connection" in capsys.readouterr().err
    assert repo.state()["revision"] == 1
    calls = connect_to_test_server(monkeypatch, app)
    assert main(args) == 0
    assert any("offset=16" in call for call in calls) and not any("offset=0" in call for call in calls)
    assert local_encoder.count("playback") == 1
    assert not list((root / ".lbx").rglob("*.mp4"))
    assert not list((repo.data_dir / "uploads").glob("*.part"))


@pytest.fixture
def published_movie(deployed, library, movie, local_encoder, monkeypatch):
    from conftest import connect_to_test_server
    from lbx.cli import main

    app, repo, _ = deployed
    root, _, _ = library
    other = root / "private/family/also.mov"
    other.write_bytes(movie.read_bytes())
    configure(root, upload_mode="original")
    connect_to_test_server(monkeypatch, app)
    assert main(["sync", str(root)]) == 0
    return app, repo


def test_playback_seek_and_private_access(published_movie, library):
    app, repo = published_movie
    root, _, owner = library
    client = app.test_client()
    url = "/_/video/trips/norway/sea.mov"
    private = "/_/video/private/family/also.mov"
    assert client.get(private).status_code == 404
    assert client.head(private, headers={"Range": "bytes=0-1"}).status_code == 404
    assert client.get("/_/video/trips/norway/fjord.jpg").status_code == 404
    assert client.get("/_/video/" + SHA).status_code == 404
    head = client.head(url)
    assert not head.data and head.content_length == len(MP4)
    assert head.mimetype == "video/mp4" and head.headers["Accept-Ranges"] == "bytes"
    assert "no-store" in head.headers["Cache-Control"]
    assert client.get(url).data == MP4
    download = client.get(url + "?download=1")
    assert (
        "attachment" in download.headers["Content-Disposition"] and "sea.mp4" in download.headers["Content-Disposition"]
    )
    assert download.data == MP4
    for spec, start, end in [
        ("0-1", 0, 2),
        ("5-", 5, len(MP4)),
        ("-4", len(MP4) - 4, len(MP4)),
        ("-1000", 0, len(MP4)),
    ]:
        response = client.get(url, headers={"Range": "bytes=" + spec})
        assert response.status_code == 206
        assert response.headers["Content-Range"] == f"bytes {start}-{end - 1}/{len(MP4)}"
        assert response.content_length == end - start and response.data == MP4[start:end]
    for spec in ["99999-", "0-1,3-4", "bad", "-0"]:
        response = client.get(url, headers={"Range": "bytes=" + spec})
        assert response.status_code == 416 and response.headers["Content-Range"] == f"bytes */{len(MP4)}"
    assert client.get(url, headers={"Range": "bytes=1-3", "If-Range": '"wrong"'}).data == MP4
    assert client.get(url, headers={"Range": "bytes=1-3", "If-Range": head.headers["ETag"]}).data == MP4[1:4]
    for key in owner["access"].values():
        client.get(private + "?key=" + key["token"])
    assert client.get(private).data == MP4
    snap, _, _ = scan(root, owner)
    snap["access"][0]["expires_at"] = 0
    repo.commit(snap, 2)
    assert client.get(private, headers={"Range": "bytes=0-1"}).status_code == 404


def test_range_reaches_s3_without_full_read(published_movie):
    pytest.importorskip("boto3")
    from lbx.storage import S3Storage

    app, repo = published_movie
    storage = S3Storage.__new__(S3Storage)
    storage.bucket, storage.prefix = "bucket", "archive"
    calls = []

    class Body(io.BytesIO):
        def read(self, size=-1):
            assert 0 < size <= 256 * 1024
            return super().read(size)

    class Client:
        def get_object(self, **kwargs):
            calls.append(kwargs)
            return {"Body": body, "ContentRange": f"bytes 3-9/{len(MP4)}"}

    body = Body(MP4[3:10])
    storage.client = Client()
    repo.storage = storage
    client = app.test_client()
    url = "/_/video/trips/norway/sea.mov"
    assert client.head(url).status_code == 200
    assert client.get("/_/video/private/family/also.mov").status_code == 404
    assert not calls
    result = client.get(url, headers={"Range": "bytes=3-9"})
    assert result.data == MP4[3:10] and body.closed
    assert calls == [{"Bucket": "bucket", "Key": f"archive/sources/{SHA[:2]}/{SHA}", "Range": "bytes=3-9"}]


def test_smart_sort_mixes_video_and_photo_dates_without_changing_metadata(published_movie, library):
    app, repo = published_movie
    root, _, owner = library
    write_json(root / "trips/manifest.json", {"sort_order": "smart"})
    snapshot, _, _ = scan(root, owner)
    originals = {item["filename"]: item for item in snapshot["media"] if item["album"] == "trips/norway"}
    photo, clip = originals["fjord.jpg"], originals["sea.mov"]
    # The photo has 2025 EXIF and the video has a 2013 creation time.
    photo["filename"] = "IMG_20100101_120000.jpg"
    clip["filename"] = "VID_20300101_120000.mov"
    undated = dict(clip, video=dict(clip["video"], taken=None))
    dated = "VID_20220408_223001.mp4"
    invalid = "VID_20220230_223001.mp4"
    snapshot["media"].append(dict(undated, filename=dated, mtime=1_800_000_000))  # 2027
    snapshot["media"].append(dict(undated, filename=invalid, mtime=1_700_000_000))  # 2023
    repo.commit(snapshot, 2, prune=True)
    client = app.test_client()
    url = "/trips/norway"
    assert '<option value="smart" selected>' in client.get(url).text
    items = client.get(url + "?tiles=1").json["photos"]
    expected = [clip["filename"], dated, invalid, photo["filename"]]
    assert [item["filename"] for item in items] == expected
    assert items[1]["metadata"]["taken"] is None
    reverse = client.get(url + "?tiles=1&sort=smart:rev").json["photos"]
    assert [item["filename"] for item in reverse] == expected[::-1]
    taken = client.get(url + "?tiles=1&sort=taken").json["photos"]
    assert [item["filename"] for item in taken] == [clip["filename"], invalid, photo["filename"], dated]


def test_video_tiles_viewer_and_search(published_movie, library):
    from conftest import source_id

    app, repo = published_movie
    root, _, owner = library
    client = app.test_client()
    manifest = root / "trips/norway/manifest.json"
    write_json(
        manifest,
        {
            "title_photo": "sea.mov",
            "highlight_photo": "sea.mov",
            "media": {"sea.mov": {"caption": "Sunset", "tags": ["voyage"]}},
        },
    )
    snap, _, _ = scan(root, owner)
    repo.commit(snap, 2)
    poster = "/_/m/" + source_id(repo, "sea.mov")
    assert poster + "?size=small" in client.get("/trips").text
    page = client.get("/trips/norway/sea.mov").text
    assert 'class="album-banner" src="' + poster + '?size=large"' in page
    assert 'id="lightbox-video"' in page and "00:12" in page and "Sunset" in page
    assert SHA not in page and "also.mov" not in page
    assert client.get(poster).mimetype == "image/jpeg"
    for url in ("/trips/norway?", "/_/search?q=Sunset&", "/_/search?tag=voyage&view=photos&"):
        batch = client.get(url + "tiles=1").json
        clip = batch["photos"][0]
        assert clip["filename"] == "sea.mov"
        assert clip["metadata"]["taken"] == "2013-02-04T10:01:00"
        assert clip["playback"] == "/_/video/trips/norway/sea.mov"
        assert clip["download"] == clip["playback"] + "?download=1"
        assert 'class="video-badge"' in batch["html"]


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="FFmpeg unavailable")
def test_real_mixed_sync_and_playback(library, deployed, monkeypatch):
    from conftest import connect_to_test_server
    from lbx.cli import main

    root, _, _ = library
    app, _repo, _ = deployed
    movie = root / "trips/norway/sea.mov"
    configure(movie.parent)
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:duration=4", "-c:v", "mpeg4", str(movie)],
        check=True,
    )
    calls = connect_to_test_server(monkeypatch, app)
    assert main(["sync", str(root)]) == 0
    assert main(["doctor", str(root), "--verify-images"]) == 0
    calls.clear()
    assert main(["sync", str(root)]) == 0 and calls == ["sync/negotiate"]
    client = app.test_client()
    url = "/_/video/trips/norway/sea.mov"
    assert client.get(url, headers={"Range": "bytes=4-7"}).data == b"ftyp"
    assert client.get("/_/raw/trips/norway/sea.mov").mimetype == "image/jpeg"
    if os.getenv("LBX_BROWSER_TESTS"):
        run_browser_test(app, "browser-video.cjs")


def test_local_video_opt_in_and_collection_exclusion(deployed, library, movie, local_encoder, monkeypatch, capsys):
    from conftest import connect_to_test_server
    from lbx.cli import main

    app, repo, _ = deployed
    root, _, owner = library
    master = root / "manifest.json"
    settings = read_json(master)
    del settings["video"], settings["sync"]
    write_json(master, settings)
    configure(movie.parent, upload_mode="display")
    other = root / "private/family/other.mp4"
    other.write_bytes(b"excluded")
    connect_to_test_server(monkeypatch, app)
    args = ["sync", str(root)]
    assert main([*args, "--dry-run", "-v"]) == 0
    report = capsys.readouterr()
    assert "1 video" in report.out and "trips/norway" in report.out
    assert "private/family" not in report.out and "other.mp4" not in report.err
    assert main(args) == 0
    assert app.test_client().get("/_/video/trips/norway/sea.mov").data == MP4
    assert "Photos and videos" in app.test_client().get("/trips/norway").text
    assert read_json(master) == settings
    assert len(local_encoder) == 2

    configure(root, upload_mode="original", quality=18)
    configure(root / "trips", videos=False, max_resolution=720)
    excluded = root / "trips/sweden"
    excluded.mkdir()
    (excluded / "skip.mp4").touch()
    snap, files, warnings = scan(root, owner)
    assert not warnings
    assert {p.name for p in files.values()} == {"fjord.jpg", "secret.jpg", "sea.mov", "other.mp4"}
    assert main(args) == 0
    with repo.connect() as db:
        rows = dict(db.execute("SELECT filename,original_hash FROM videos JOIN media ON media.id=videos.media_id"))
        assert rows == {"sea.mov": None, "other.mp4": hashlib.sha256(other.read_bytes()).hexdigest()}

    sea = next(m for m in snap["media"] if m["filename"] == "sea.mov")
    configure(movie.parent, videos=False)
    snap, _, _ = scan(root, owner)
    snap["media"].append(sea)
    with pytest.raises(LBXError, match="enabled video"):
        repo.plan(snap)
    assert main(args) == 1
    assert main([*args, "--prune", "--apply"]) == 0
    assert app.test_client().get("/_/video/trips/norway/sea.mov").status_code == 404


def test_duplicate_video_uses_effective_settings_per_album(deployed, library, movie, local_encoder, monkeypatch):
    from conftest import connect_to_test_server
    from lbx.cli import main

    app, repo, _ = deployed
    root, _, _ = library
    other = root / "private/family/other.mp4"
    other.write_bytes(movie.read_bytes())
    configure(root, max_resolution=720, max_fps=25)
    configure(root / "private", upload_mode="original", quality=21)
    configure(other.parent, quality=19)
    encodes = []

    def convert(clip, settings, output, *, on_time):
        encodes.append((settings["max_resolution"], settings["max_fps"], settings["quality"]))
        output.write_bytes(MP4[:-1] + bytes([settings["quality"]]))

    monkeypatch.setattr("lbx.video.convert", convert)
    connect_to_test_server(monkeypatch, app)
    args = ["sync", str(root)]
    assert main(args) == 0
    assert sorted(encodes) == [(720, 25, 19), (720, 25, 22)]
    assert local_encoder == ["poster"]
    with repo.connect() as db:
        rows = db.execute("SELECT playback_hash,original_hash FROM videos").fetchall()
        assert len({row[0] for row in rows}) == 2
        assert {row[1] for row in rows} == {None, hashlib.sha256(movie.read_bytes()).hexdigest()}
    configure(other.parent, quality=22)
    assert main(args) == 0
    assert len(encodes) == 2 and local_encoder == ["poster"]


def test_server_must_recognize_album_overrides(deployed, library, movie, local_encoder, monkeypatch, capsys):
    from lbx.cli import main

    root, _, _ = library
    configure(root, upload_mode="original")
    configure(movie.parent, upload_mode="display")
    monkeypatch.setattr("lbx.cli.Client.request", lambda *a: {"video_uploads": []})
    assert main(["sync", str(root)]) == 1
    assert "Upgrade the server" in capsys.readouterr().err
    assert not local_encoder


def test_pruned_video_retains_its_poster_playback_and_original(published_movie, library, movie, capsys):
    from lbx.audit import audit
    from lbx.images import source_key

    _, repo = published_movie
    root, _, owner = library
    configure(root, videos=False)
    snap, _, _ = scan(root, owner)
    with repo.connect() as db:
        size = db.execute("""SELECT sum(byte_size) FROM sources WHERE hash IN (
            SELECT source_hash FROM media JOIN videos ON media.id=videos.media_id
            UNION SELECT playback_hash FROM videos UNION SELECT original_hash FROM videos)""").fetchone()[0]
    assert repo.plan(snap)["trash"]["bytes"] == size
    repo.commit(snap, 2, prune=True)
    audit(repo.data_dir, purge=True, include_sources=True)
    assert "Trash uploads" in capsys.readouterr().out
    with repo.connect() as db:
        rows = db.execute("SELECT * FROM trash").fetchall()
        assert {r["filename"] for r in rows} == {"sea.mov", "also.mov"}
        for row in rows:
            assert row["seconds"] == 12 and row["upload_mode"] == "original"
            assert row["original_hash"] == hashlib.sha256(movie.read_bytes()).hexdigest()
            assert row["playback_hash"] == SHA
            for field in ("source_hash", "playback_hash", "original_hash"):
                assert repo.storage.exists(source_key(row[field]))
    configure(root, upload_mode="original")
    assert repo.plan(scan(root, owner)[0])["video_uploads"] == []
