import hashlib
import io

import pytest

from lbx.cli import main
from lbx.images import display_copy, source_key
from lbx.web import create_app


def cache(repo, sha, filename):
    key = f"variants/v1/{sha}/{filename}"
    repo.storage.put(key, io.BytesIO(b"cached"))
    return repo.storage.root / key


def run_audit(repo, *args):
    return main(["audit", "--data", str(repo.data_dir), *args])


def test_preview_then_purge_obsolete_variants_only(deployed, capsys):
    _, repo, snapshot = deployed
    sha = snapshot["media"][0]["source_hash"]
    current = cache(repo, sha, "480.jpeg")
    obsolete = [cache(repo, sha, name) for name in ("480.webp", "320.jpeg")]
    obsolete.append(cache(repo, "a" * 64, "800.jpeg"))
    untracked = repo.storage.root / source_key("b" * 64)
    repo.storage.put(source_key("b" * 64), io.BytesIO(b"unknown"))
    extras = [cache(repo, sha, "notes.txt"), cache(repo, "unrelated", "480.jpeg"), untracked]
    before = repo.state()
    assert run_audit(repo, "-v") == 0
    report = capsys.readouterr().out
    assert "Would remove 3 files (18 B)" in report and "480.webp" in report
    assert "Untracked uploads" in report and all(path.exists() for path in obsolete)
    assert run_audit(repo, "--purge") == 0
    assert not any(path.exists() for path in obsolete)
    assert all(path.exists() for path in [current, *extras])
    assert repo.state() == before and repo.plan(snapshot)["unchanged"]
    assert run_audit(repo, "--include-sources", "--purge") == 0
    assert untracked.exists() and "Removed 0 files" in capsys.readouterr().out


def test_display_cleanup_preserves_replaced_originals_and_pruned_display_copies(deployed):
    _, repo, snapshot = deployed
    snapshot["site"].update(upload_mode="display", max_size=2400, cache_formats=["jpeg", "webp"])
    for item in snapshot["media"]:
        master = item["source_hash"]
        data = display_copy(repo.storage.root / source_key(master), 2400)
        sha = hashlib.sha256(data).hexdigest()
        repo.upload(sha, io.BytesIO(data), len(data), master_hash=master, display_size=2400)
    repo.commit(snapshot, 1)
    # 600 px display copies need just the smallest JPEG, but every WebP size.
    stale = [cache(repo, sha, f"{bound}.jpeg") for bound in (800, 1600, 2400)]
    keep = [cache(repo, sha, "480.jpeg"), cache(repo, sha, "2400.webp")]
    assert run_audit(repo, "--include-sources") == 0
    assert all(path.exists() for path in stale)
    assert run_audit(repo, "--purge") == 0
    assert not any(path.exists() for path in stale)
    assert repo.storage.exists(source_key(master))
    assert run_audit(repo, "--purge", "--include-sources") == 0
    assert all(path.exists() for path in keep)
    assert repo.storage.exists(source_key(master))
    assert repo.plan(snapshot)["unchanged"]
    snapshot["media"] = []
    repo.commit(snapshot, 2, prune=True)
    assert run_audit(repo, "--purge", "--include-sources") == 0
    assert not any(path.exists() for path in keep)
    with repo.connect() as db:
        assert db.execute("SELECT count(*) FROM display_sources").fetchone()[0] == 2
        assert db.execute("SELECT count(*) FROM sources").fetchone()[0] == 4
        assert set(map(tuple, db.execute("SELECT reason,upload_mode FROM trash"))) == {
            ("replaced", "original"),
            ("removed", "display"),
        }
    assert repo.storage.exists(source_key(sha))


def test_pruning_one_reference_does_not_purge_a_shared_private_hidden_source(deployed):
    _, repo, snapshot = deployed
    secret = next(item for item in snapshot["media"] if item["album"] == "private/family")
    sha = secret["source_hash"]
    snapshot["media"].append(dict(secret, album="trips/norway"))
    repo.commit(snapshot, 1)
    snapshot["media"] = [secret]
    next(node for node in snapshot["nodes"] if node["path"] == secret["album"])["enabled"] = False
    repo.commit(snapshot, 2, prune=True)
    assert run_audit(repo, "--purge", "--include-sources") == 0
    assert repo.storage.exists(source_key(sha)) and repo.plan(snapshot)["unchanged"]
    with repo.connect() as db:
        assert db.execute("SELECT count(*) FROM sources").fetchone()[0] == 2


def test_interrupted_purge_reports_stale_records_separately_from_files(deployed, capsys):
    _, repo, snapshot = deployed
    sha = "c" * 64
    with repo.connect() as db:
        repo.record_source(db, sha, 12, {})
    cache(repo, sha, "480.jpeg")
    assert run_audit(repo, "--include-sources", "-v") == 0
    preview = capsys.readouterr().out
    assert source_key(sha) in preview
    assert "Would remove 1 file (6 B) and 1 stale database record" in preview
    assert run_audit(repo, "--purge") == 0
    assert run_audit(repo, "--include-sources", "--purge") == 0
    assert "Removed 0 files (0 B) and 1 stale database record" in capsys.readouterr().out
    assert run_audit(repo) == 0
    assert "records without files" not in capsys.readouterr().out
    assert repo.plan(snapshot)["unchanged"]


def test_audit_refuses_broken_live_sources_before_removing_anything(deployed, capsys):
    _, repo, snapshot = deployed
    first, second = [repo.storage.root / source_key(item["source_hash"]) for item in snapshot["media"]]
    first.unlink()
    second.write_bytes(b"short")
    stale = cache(repo, "c" * 64, "480.jpeg")
    assert run_audit(repo, "--purge", "--include-sources") == 1
    errors = capsys.readouterr().err
    assert f"Missing upload: {source_key(first.name)}" in errors
    assert f"Wrong upload size: {source_key(second.name)}" in errors
    assert stale.exists()


def test_purge_skips_symlinks_and_does_not_follow_external_directories(deployed, tmp_path):
    _, repo, _ = deployed
    directory = repo.storage.root / "variants/v1"
    external = tmp_path / "outside"
    external.mkdir()
    (external / "480.jpeg").write_bytes(b"keep")
    keep = cache(repo, "a" * 64, "notes.txt")
    (directory / ("b" * 64)).symlink_to(external, target_is_directory=True)
    (keep.parent / "800.jpeg").symlink_to(external / "480.jpeg")
    assert run_audit(repo, "--purge") == 0
    assert (external / "480.jpeg").read_bytes() == b"keep"
    assert (keep.parent / "800.jpeg").is_symlink()


def test_audit_refuses_wrong_directory_empty_server_and_s3(tmp_path, monkeypatch, capsys):
    directory = tmp_path / "unknown"
    assert main(["audit", "--data", str(directory)]) == 1
    assert not directory.exists()
    repo = create_app(directory).extensions["lbx"]
    stale = cache(repo, "f" * 64, "480.jpeg")
    assert run_audit(repo, "--purge") == 1
    assert "Run sync first" in capsys.readouterr().err
    monkeypatch.setenv("LBX_S3_BUCKET", "example")
    assert run_audit(repo, "--purge") == 1
    assert "filesystem storage only" in capsys.readouterr().err
    assert stale.exists()


def test_failed_upload_does_not_publish_storage_rows(deployed, monkeypatch):
    _, repo, snapshot = deployed
    master = snapshot["media"][0]["source_hash"]
    data = display_copy(repo.storage.root / source_key(master), 100)
    sha = hashlib.sha256(data).hexdigest()

    def fail(*args):
        raise OSError("Disk full")

    monkeypatch.setattr(repo.storage, "put", fail)
    with pytest.raises(OSError, match="Disk full"):
        repo.upload(sha, io.BytesIO(data), len(data), master_hash=master, display_size=100)
    with repo.connect() as db:
        assert not db.execute("SELECT * FROM sources WHERE hash=?", (sha,)).fetchone()
        assert not db.execute("SELECT * FROM display_sources").fetchall()


def test_unpublished_uploads_can_still_be_purged(deployed):
    _, repo, snapshot = deployed
    master = snapshot["media"][0]["source_hash"]
    data = display_copy(repo.storage.root / source_key(master), 100)
    sha = hashlib.sha256(data).hexdigest()
    repo.upload(sha, io.BytesIO(data), len(data), master_hash=master, display_size=100)
    assert run_audit(repo, "--purge") == 0
    assert repo.storage.exists(source_key(sha))
    assert run_audit(repo, "--purge", "--include-sources") == 0
    assert not repo.storage.exists(source_key(sha))
    with repo.connect() as db:
        assert not db.execute("SELECT * FROM display_sources").fetchall()
        assert not db.execute("SELECT * FROM sources WHERE hash=?", (sha,)).fetchall()
