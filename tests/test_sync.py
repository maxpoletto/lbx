import copy
import hashlib
import io
import json
import shutil
import sqlite3
from urllib.error import HTTPError

import pytest

from conftest import OWNER_KEY, connect_to_test_server, photo
from lbx import profiles
from lbx.cli import Client, main
from lbx.db import Conflict, Repository
from lbx.library import scan
from lbx.storage import FilesystemStorage
from lbx.util import LBXError, write_json
from lbx.web import create_app

OWNER = {"Authorization": "Bearer " + OWNER_KEY}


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
        original = db.execute(
            "SELECT public_id FROM sources s JOIN media m ON m.source_hash=s.hash WHERE m.filename='fjord.jpg'"
        ).fetchone()[0]
    shutil.copyfile(root / "trips/norway/fjord.jpg", root / "trips/norway/duplicate.jpg")
    (root / "trips/norway/fjord.jpg").rename(root / "trips/norway/moved.jpg")
    snapshot, files, _ = scan(root, credentials)
    plan = repo.plan(snapshot)
    assert not plan["missing"]
    assert plan["trash"]["bytes"] == 0
    repo.commit(snapshot, 1, prune=True)
    rebuilt = Repository(tmp_path / "rebuilt", FilesystemStorage(tmp_path / "rebuilt/objects"))
    for source_hash, path in files.items():
        rebuilt.upload(source_hash, io.BytesIO(path.read_bytes()), path.stat().st_size)
    rebuilt.commit(snapshot, 0)
    with rebuilt.connect() as db:
        assert db.execute("SELECT count(*) FROM sources").fetchone()[0] == 2
        assert db.execute("SELECT count(*) FROM media").fetchone()[0] == 3
        assert (
            db.execute(
                "SELECT public_id FROM sources s JOIN media m ON m.source_hash=s.hash WHERE m.filename='moved.jpg'"
            ).fetchone()[0]
            == original
        )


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
        token = db.execute(
            "SELECT s.public_id FROM sources s JOIN media m ON m.source_hash=s.hash WHERE m.filename='fjord.jpg'"
        ).fetchone()[0]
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


@pytest.mark.parametrize(
    "section, field, value",
    [
        ("identity", "secret", "short"),
        ("site", "max_size", True),
        ("site", "author", {}),
        ("site", "featured_tags", ["duplicate", "duplicate"]),
        ("access", "token_hash", "invalid"),
        ("access", "expires_at", False),
        ("album", "title", {"invalid language": "test"}),
        ("album", "tags", [1]),
        ("album", "aliases", "instead-of-list"),
        ("album", "title_photo", []),
        ("album", "manifest_hash", None),
        ("album", "parent", "wrong-folder"),
        ("album", "acl", [["unknown"]]),
        ("album", "acl", [["inner"]]),  # Drops the parent's required key.
        ("album", "acl", [["inner", "outer"]]),  # Would let either key satisfy it.
        ("parent", "enabled", False),  # The child is still enabled.
        ("photo", "source_hash", "bad"),
        ("photo", "mtime", None),
        ("photo", "mtime", 2**64),
        ("photo", "filename", "sub/photo.jpg"),
        ("photo", "tags", [""]),
        ("photo", "caption", {}),
    ],
)
def test_invalid_snapshot_rejected_before_negotiation_and_publication(deployed, section, field, value):
    app, repo, snapshot = deployed
    client = app.test_client()
    nodes = {node["path"]: node for node in snapshot["nodes"]}
    parts = {
        "site": snapshot["site"],
        "identity": snapshot["identity"],
        "access": snapshot["access"][0],
        "parent": nodes["private"],
        "album": nodes["private/family"],
        "photo": snapshot["media"][0],
    }
    parts[section][field] = value
    before = repo.state()
    for endpoint, body in (("negotiate", snapshot), ("commit", {"snapshot": snapshot, "revision": 1})):
        response = client.post("/_/api/v1/sync/" + endpoint, json=body, headers=OWNER)
        assert response.status_code == 400 and response.json["error"]
        assert repo.state() == before
    assert client.get("/private/family").status_code == 403


@pytest.mark.parametrize("field", ["nodes", "access", "media"])
def test_snapshot_entries_must_be_unique(deployed, field):
    _, repo, snapshot = deployed
    snapshot[field].append(snapshot[field][0])
    with pytest.raises(LBXError, match="unique|Duplicate"):
        repo.plan(snapshot)


def test_stricter_child_access_is_valid_regardless_of_node_order(deployed):
    _, repo, snapshot = deployed
    nodes = {node["path"]: node for node in snapshot["nodes"]}
    nodes["private"]["acl"] = [["outer", "inner"]]
    nodes["private/family"]["acl"] = [["inner"]]
    snapshot["nodes"].reverse()
    assert repo.commit(snapshot, 1)["revision"] == 2


def test_cli_sync_dry_run_and_real_publish(library, tmp_path, monkeypatch, capsys):
    root, _, credentials = library
    app = create_app(tmp_path / "cli-server", api_key=credentials["api_key"])
    connect_to_test_server(monkeypatch, app)
    arguments = ["sync", str(root)]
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
    assert main([*arguments, "--prune", "--apply"]) == 0
    assert app.extensions["lbx"].state()["revision"] == 3


def test_remote_http_requires_explicit_opt_in():
    with pytest.raises(LBXError, match="HTTPS"):
        Client("http://example.test", "secret")
    Client("http://example.test", "secret", allow_http=True)
    Client("https://example.test", "secret")
    Client("http://127.0.0.1:8001", "secret")
    Client("http://[::1]:8001", "secret")


@pytest.mark.parametrize("url", ["http://[::1", "http://localhost:65536", "https://@host", "https://a b"])
def test_invalid_server_urls_are_cli_errors(library, url, capsys):
    root, _, _ = library
    assert main(["status", str(root), "--server", url]) == 1
    assert "server URL" in capsys.readouterr().err


def test_cli_status_uses_owner_credentials_and_reports_rejection(library, deployed, monkeypatch, capsys):
    root, _, _ = library
    app, _, _ = deployed
    connect_to_test_server(monkeypatch, app)
    assert main(["status", str(root)]) == 0
    assert json.loads(capsys.readouterr().out)["photos"] == 2
    monkeypatch.setenv("LBX_API_KEY", "wrong-key")
    assert main(["status", str(root)]) == 1
    assert capsys.readouterr().err == "lbx: Owner authentication required\n"


@pytest.mark.parametrize(
    "status, body, message",
    [
        (200, b"<html>", "Invalid response"),
        (200, b"[]", "Invalid response"),
        (502, b"<html>", "HTTP 502"),
    ],
)
def test_cli_handles_unexpected_server_responses(library, monkeypatch, capsys, status, body, message):
    def unexpected_response(request, *, timeout):
        if status >= 400:
            raise HTTPError(request.full_url, status, "Bad Gateway", {}, io.BytesIO(body))
        return io.BytesIO(body)

    monkeypatch.setattr("lbx.cli.urlopen", unexpected_response)
    root, _, _ = library
    assert main(["status", str(root)]) == 1
    assert message in capsys.readouterr().err


@pytest.mark.parametrize("arguments", [("doctor",), ("sync",), ("sync", "--dry-run"), ("sync", "--prune")])
def test_invalid_tree_reports_all_problems_without_server_calls(library, deployed, monkeypatch, capsys, arguments):
    root, _, _ = library
    app, repo, _ = deployed
    cache = profiles.cache_path(root)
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


def test_trash_tracks_the_old_filename_and_metadata_only_on_successful_commit(deployed):
    _, repo, snapshot = deployed
    old = next(item for item in snapshot["media"] if item["filename"] == "fjord.jpg")
    old["caption"] = "A fjord"
    repo.commit(snapshot, 1)
    snapshot["media"].remove(old)
    with repo.connect() as db:
        assert not db.execute("SELECT * FROM trash").fetchall()
        db.execute("CREATE TRIGGER fail BEFORE DELETE ON media BEGIN SELECT RAISE(ABORT,'oops'); END")
    with pytest.raises(sqlite3.IntegrityError):
        repo.commit(snapshot, 2, prune=True)
    with repo.connect() as db:
        assert not db.execute("SELECT * FROM trash").fetchall()
        db.execute("DROP TRIGGER fail")
    repo.commit(snapshot, 2, prune=True)
    with repo.connect() as db:
        [entry] = db.execute("SELECT * FROM trash").fetchall()
        assert entry["revision"] == 3 and entry["removed_at"] > 0
        assert entry["reason"] == "removed" and entry["playback_hash"] is None
        for key in ("album", "filename", "source_hash", "mtime"):
            assert entry[key] == old[key]
        for key in ("title", "caption", "tags"):
            assert json.loads(entry[key]) == old[key]


def test_prune_previews_entire_sync_and_lists_removals_by_scope(library, deployed, monkeypatch, capsys):
    root, _, _ = library
    app, repo, _ = deployed
    calls = connect_to_test_server(monkeypatch, app)
    write_json(root / "private/manifest.json", {"sync": []})
    (root / "trips/norway/fjord.jpg").unlink()
    photo(root / "trips/norway/new.jpg", "blue")
    args = ["sync", str(root), "--prune"]
    cache = profiles.cache_path(root)
    before = cache.read_bytes() if cache.exists() else None
    assert main(args) == 0
    output = capsys.readouterr().out
    assert "1 album ·" in output and "1 source upload" in output
    assert "Collection  private" in output and "Album  private/family  (1 file)" in output
    assert "trips/norway/fjord.jpg" in output and "secret.jpg" not in output
    assert "Trash" in output and "--prune --apply" in output
    assert calls == ["sync/negotiate"] and repo.state()["revision"] == 1
    assert (cache.read_bytes() if cache.exists() else None) == before
    assert main([*args, "--apply"]) == 0
    assert calls[-1] == "sync/commit" and repo.state()["revision"] == 2
    assert app.test_client().get("/private/family").status_code == 404
    with repo.connect() as db:
        assert db.execute("SELECT count(*) FROM trash").fetchone()[0] == 2


@pytest.mark.parametrize("options", [[], ["--prune", "--dry-run"]])
def test_invalid_sync_apply_never_contacts_server(library, deployed, monkeypatch, capsys, options):
    calls = connect_to_test_server(monkeypatch, deployed[0])
    assert main(["sync", str(library[0]), "--apply", *options]) == 1
    assert "--apply" in capsys.readouterr().err and not calls


def test_prune_requires_server_with_trash(library, deployed, monkeypatch, capsys):
    root, _, _ = library
    app, repo, _ = deployed
    (root / "trips/norway/fjord.jpg").unlink()
    calls = connect_to_test_server(monkeypatch, app)
    plan = repo.plan
    monkeypatch.setattr(repo, "plan", lambda snap: {k: v for k, v in plan(snap).items() if k != "trash"})
    assert main(["sync", str(root), "--prune", "--apply"]) == 1
    assert "Upgrade" in capsys.readouterr().err and calls == ["sync/negotiate"]
