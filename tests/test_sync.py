import copy
import io
import json
import shutil
import sqlite3

import pytest

from lbx.cli import main
from lbx.db import Conflict, Repository
from lbx.library import scan
from lbx.storage import FilesystemStorage
from lbx.util import LBXError, read_json, write_json
from conftest import photo

OWNER = {"Authorization": "Bearer owner-" + "x" * 40}


def test_authenticated_api_and_atomic_missing_upload(deployed):
    app, repo, snapshot = deployed
    client = app.test_client()
    assert client.get("/_/api/v1/status").status_code == 401
    response = client.get("/_/api/v1/status", headers=OWNER)
    assert response.json["photos"] == 2
    changed = copy.deepcopy(snapshot)
    changed["media"][0]["source_hash"] = "0" * 64
    response = client.post("/_/api/v1/sync/commit", json={"snapshot": changed, "revision": 1}, headers=OWNER)
    assert response.status_code == 409
    assert repo.state()["revision"] == 1
    assert client.get("/trips/norway").status_code == 200


def test_hash_mismatch_and_bad_image_not_accepted(deployed):
    app, repo, _ = deployed
    response = app.test_client().put("/_/api/v1/sources/" + "0" * 64, data=b"not an image", headers=OWNER)
    assert response.status_code == 400
    import hashlib
    payload = b"not an image"
    source_hash = hashlib.sha256(payload).hexdigest()
    response = app.test_client().put("/_/api/v1/sources/" + source_hash, data=payload, headers=OWNER)
    assert response.status_code == 400
    with repo.connect() as db:
        assert db.execute("SELECT count(*) FROM sources").fetchone()[0] == 2


def test_revision_conflict_and_prune(deployed):
    _, repo, snapshot = deployed
    changed = copy.deepcopy(snapshot)
    changed["media"] = [m for m in snapshot["media"] if m["filename"] != "fjord.jpg"]
    with pytest.raises(Conflict, match="--prune"):
        repo.commit(changed, 1)
    assert repo.state()["revision"] == 1
    repo.commit(changed, 1, prune=True)
    with pytest.raises(Conflict, match="changed during sync"):
        repo.commit(snapshot, 1)
    with repo.connect() as db:
        assert db.execute("SELECT count(*) FROM media").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM media_fts WHERE media_fts MATCH 'mountain'").fetchone()[0] == 0


def test_dedup_and_stable_identity_across_move_and_rebuild(library, deployed, tmp_path):
    root, _, credentials = library
    _, repo, _ = deployed
    with repo.connect() as db:
        original = db.execute("SELECT public_id FROM sources s JOIN media m ON m.source_hash=s.hash WHERE m.filename='fjord.jpg'").fetchone()[0]
    shutil.copyfile(root / "trips/norway/fjord.jpg", root / "trips/norway/duplicate.jpg")
    (root / "trips/norway/fjord.jpg").rename(root / "trips/norway/moved.jpg")
    snapshot, files, _ = scan(root, credentials)
    assert not repo.plan(snapshot)["missing"]
    repo.commit(snapshot, 1, prune=True)
    rebuilt = Repository(tmp_path / "rebuilt", FilesystemStorage(tmp_path / "rebuilt/objects"))
    for source_hash, path in files.items():
        rebuilt.upload(source_hash, io.BytesIO(path.read_bytes()), path.stat().st_size)
    rebuilt.commit(snapshot, 0)
    with rebuilt.connect() as db:
        assert db.execute("SELECT count(*) FROM sources").fetchone()[0] == 2
        assert db.execute("SELECT count(*) FROM media").fetchone()[0] == 3
        assert db.execute("SELECT public_id FROM sources s JOIN media m ON m.source_hash=s.hash WHERE m.filename='moved.jpg'").fetchone()[0] == original


def test_metadata_only_no_upload_and_fts_updated(deployed):
    app, repo, snapshot = deployed
    changed = copy.deepcopy(snapshot)
    next(m for m in changed["media"] if m["filename"] == "fjord.jpg")["title"] = "Cinnamon afternoon"
    assert repo.plan(changed)["missing"] == []
    repo.commit(changed, 1)
    assert b"fjord.jpg" in app.test_client().get("/_/search?q=cinnamon").data
    assert b"fjord.jpg" not in app.test_client().get("/_/search?q=mountain").data
    assert repo.plan(changed)["unchanged"]


def test_removing_album_manifest_applies_defaults_without_upload(library, deployed):
    root, _, credentials = library
    app, repo, _ = deployed
    with repo.connect() as db:
        token = db.execute("SELECT s.public_id FROM sources s JOIN media m ON m.source_hash=s.hash WHERE m.filename='fjord.jpg'").fetchone()[0]
    (root / "trips/norway/manifest.json").unlink()
    snapshot, _, _ = scan(root, credentials)
    plan = repo.plan(snapshot)
    assert not plan["missing"]
    assert plan["remove"] == plan["remove_nodes"] == 0
    repo.commit(snapshot, plan["revision"])
    client = app.test_client()
    page = client.get("/trips/norway")
    assert page.status_code == 200
    assert b"<h1>norway</h1>" in page.data
    assert b'"caption": "fjord"' in page.data
    assert client.get("/_/m/" + token).status_code == 200
    assert b"fjord.jpg" in client.get("/_/search?q=fjord").data
    assert b"fjord.jpg" not in client.get("/_/search?q=mountain").data
    assert client.get("/north").status_code == 404


def test_consistent_database_backup(deployed, tmp_path):
    _, repo, _ = deployed
    target = tmp_path / "backup.sqlite3"
    repo.backup(target)
    with sqlite3.connect(target) as db:
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert db.execute("SELECT count(*) FROM media").fetchone()[0] == 2


def test_malformed_snapshot_cannot_modify_state(deployed):
    app, repo, _ = deployed
    response = app.test_client().post("/_/api/v1/sync/negotiate", json={"nodes": []}, headers=OWNER)
    assert response.status_code == 400
    assert repo.state()["revision"] == 1


def test_cli_sync_dry_run_and_real_publish(library, tmp_path, monkeypatch, capsys):
    from lbx.cli import Client
    from lbx.web import create_app
    root, credentials_path, _ = library
    app = create_app(tmp_path / "cli-server", api_key=read_json(credentials_path)["api_key"])
    client = app.test_client()

    def request(self, method, endpoint, value=None, *, raw=None):
        response = client.open("/_/api/v1/" + endpoint, method=method,
                               json=value if raw is None else None, data=raw,
                               headers={"Authorization": "Bearer " + self.api_key})
        if response.status_code >= 400:
            raise LBXError(response.json["error"])
        return response.json

    monkeypatch.setattr(Client, "request", request)
    arguments = ["sync", str(root), "--credentials", str(credentials_path)]
    assert main([*arguments, "--dry-run"]) == 0
    assert app.extensions["lbx"].state()["revision"] == 0
    assert main(arguments) == 0
    assert app.extensions["lbx"].state()["revision"] == 1
    assert main(arguments) == 0
    assert app.extensions["lbx"].state()["revision"] == 1
    photo(root / "trips/norway/new.jpg", "orange")
    assert main(arguments) == 0
    assert app.extensions["lbx"].state()["revision"] == 2
    (root / "trips/norway/new.jpg").unlink()
    assert main(arguments) == 1
    assert app.extensions["lbx"].state()["revision"] == 2
    assert main([*arguments, "--prune"]) == 0
    assert app.extensions["lbx"].state()["revision"] == 3


def test_remote_http_requires_explicit_opt_in():
    from lbx.cli import Client
    with pytest.raises(LBXError, match="HTTPS"):
        Client("http://example.test", "secret")
    Client("https://example.test", "secret")
    Client("http://127.0.0.1:8001", "secret")


@pytest.mark.parametrize("arguments", [("doctor",), ("sync",), ("sync", "--dry-run"), ("sync", "--prune")])
def test_invalid_tree_reports_all_problems_without_server_calls(library, deployed, monkeypatch, capsys, arguments):
    from lbx.cli import Client

    root, _, _ = library
    app, repo, _ = deployed
    cache = root / ".lbx/hash-cache.json"
    before = cache.read_bytes()
    for name in ("mixed-one", "mixed-two"):
        photo(root / name / "loose.jpg")
        photo(root / name / "sub/photo.jpg")
    (root / "ignored.raw").write_bytes(b"unsupported file")

    def must_not_request(*args, **kwargs):
        pytest.fail("Invalid library caused a server request")

    monkeypatch.setattr(Client, "request", must_not_request)
    assert main([arguments[0], str(root), *arguments[1:]]) == 1

    error = capsys.readouterr().err
    assert "2 errors, 1 warning" in error
    assert str(root / "mixed-one") in error
    assert str(root / "mixed-two") in error
    assert str(root / "ignored.raw") in error
    assert "No files were uploaded or published" in error
    assert repo.state()["revision"] == 1
    assert app.test_client().get("/trips/norway").status_code == 200
    assert cache.read_bytes() == before


def test_doctor_verify_images_collects_all_corrupt_sources(library, capsys):
    root, _, _ = library
    album = root / "corrupt"
    album.mkdir()
    (album / "bad-one.jpg").write_bytes(b"not an image")
    (album / "bad-two.png").write_bytes(b"also not an image")
    (album / "notes.txt").write_text("Not a photo", encoding="utf-8")

    assert main(["doctor", str(root), "--verify-images"]) == 1

    error = capsys.readouterr().err
    assert "2 errors, 1 warning" in error
    assert str(album / "bad-one.jpg") in error
    assert str(album / "bad-two.png") in error
    assert str(album / "notes.txt") in error
