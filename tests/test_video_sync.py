import hashlib
import io

import pytest

from conftest import OWNER_KEY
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


def configure(root, **settings):
    manifest = root / "manifest.json"
    write_json(manifest, dict(read_json(manifest), video=settings))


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
    assert "2 videos" in capsys.readouterr().out
    assert not local_encoder and calls == ["sync/negotiate"]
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
    configure(root, upload_mode="disabled")
    assert main(args) == 1
    assert main([*args, "--prune"]) == 0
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
