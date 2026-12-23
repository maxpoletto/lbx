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
