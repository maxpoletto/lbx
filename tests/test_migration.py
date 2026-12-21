import pytest

from conftest import photo
from lbx import profiles
from lbx.cli import main
from lbx.db import public_id
from lbx.library import scan
from lbx.util import new_identity, read_json, write_json


def legacy_library(tmp_path, kind="unnamed"):
    root = tmp_path / "exports"
    manifest = {"version": "1", "name": "Photos", "default_enabled": True, "max_size": 2400}
    identity = new_identity()
    config = profiles.config_path(identity["site_id"])
    owner = {
        "site_id": identity["site_id"],
        "api_key": "a" * 42,
        "server": "http://127.0.0.1:8001",
        "access": {"friends": {"token": "secret-" + "b" * 32, "expires_at": None}},
    }
    credentials = root.with_suffix(".owner.json")
    if kind == "named":
        credentials = config.with_name("owner.json")
    if kind == "custom":
        credentials = tmp_path / "separate.json"
    if kind in ("named", "registered"):
        write_json(
            config,
            {
                "site_id": identity["site_id"],
                "name": "my-photos",
                "root": str(root),
                "credentials": str(credentials),
                "server": "https://photos.example",
            },
            private=True,
        )
    write_json(credentials, owner, private=True)
    write_json(root / "manifest.json", manifest)
    write_json(root / ".lbx/identity.json", identity, private=True)
    write_json(root / ".lbx/hash-cache.json", {"cached": "caption"})
    photo(root / "album/pic.jpg")
    write_json(root / "album/manifest.json", {"access": ["friends"], "visibility": "private"})
    return root, identity, credentials, config


def files(folder):
    return {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}


@pytest.mark.parametrize("kind", ["unnamed", "registered", "named", "custom"])
def test_migration_preserves_credentials_urls_and_cache(kind, tmp_path, capsys):
    root, identity, credentials, config = legacy_library(tmp_path, kind)
    args = ["library", "migrate", str(root)]
    if kind == "custom":
        args += ["--credentials", str(credentials)]
    owner = read_json(credentials)
    manifest = read_json(root / "manifest.json")
    before = files(tmp_path)
    assert main(args) == 0
    preview = capsys.readouterr().out
    assert "--apply" in preview and str(config) in preview
    assert files(tmp_path) == before
    assert main([*args, "--apply"]) == 0
    output = capsys.readouterr()
    for secret in (identity["secret"], owner["api_key"], owner["access"]["friends"]["token"]):
        assert secret not in preview + output.out + output.err
    assert read_json(root / "manifest.json") == dict(manifest, site_id=identity["site_id"])
    assert not (root / ".lbx").exists()
    assert credentials.exists() == (kind == "custom")
    assert config.stat().st_mode & 0o777 == 0o600
    assert read_json(config.with_name("hash-cache.json")) == {"cached": "caption"}
    profile = read_json(config)
    assert profile["access"] == owner["access"] and profile["api_key"] == owner["api_key"]
    if kind in ("named", "registered"):
        assert main(["my-photos", "tree"]) == 0
        assert profile["server"] == "https://photos.example"
    else:
        assert profile["server"] == owner["server"]
    assert main(["tree", str(root)]) == 0
    snapshot, sources, _ = scan(root, profile)
    assert snapshot["identity"] == identity
    sha = next(iter(sources))
    assert public_id(snapshot["identity"]["secret"], sha) == public_id(identity["secret"], sha)
    after = files(tmp_path)
    assert main([*args, "--apply"]) == 0
    assert files(tmp_path) == after


@pytest.mark.parametrize("error", ["mismatch", "missing", "profile", "conflicting manifest", "symlink"])
def test_migration_rejects_inconsistent_inputs_without_writes(error, tmp_path):
    root, _, owner, config = legacy_library(tmp_path)
    if error == "mismatch":
        write_json(owner, dict(read_json(owner), site_id="f" * 32))
    elif error == "missing":
        owner.unlink()
    elif error == "profile":
        write_json(config, new_identity())
    elif error == "symlink":
        alternate = owner.rename(tmp_path / "moved")
        owner.symlink_to(alternate)
    else:
        manifest = root / "manifest.json"
        write_json(manifest, dict(read_json(manifest), site_id="e" * 32))
    before = files(tmp_path)
    assert main(["library", "migrate", str(root), "--apply"]) == 1
    assert files(tmp_path) == before


def test_migration_leaves_unrelated_files_and_rolls_back_failed_install(tmp_path, monkeypatch):
    root, _, _, _ = legacy_library(tmp_path, "registered")
    extra = root / ".lbx/notes.txt"
    extra.write_text("mine")
    before = files(tmp_path)
    args = ["library", "migrate", str(root), "--apply"]

    def fail_on_manifest(path, *args, **kwargs):
        if path == root / "manifest.json":
            raise OSError("disk full")
        return write_json(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(profiles, "write_json", fail_on_manifest)
        assert main(args) == 1
    assert files(tmp_path) == before
    assert main(args) == 0
    assert list((root / ".lbx").iterdir()) == [extra]


def test_damaged_cache_is_left_in_place_and_rebuilt_in_the_profile(tmp_path, capsys):
    root, _, _, config = legacy_library(tmp_path)
    old = root / ".lbx/hash-cache.json"
    old.write_text("not json")
    args = ["library", "migrate", str(root)]
    assert main(args) == 0
    assert "cache" in capsys.readouterr().out
    assert main([*args, "--apply"]) == 0
    assert old.read_text() == "not json"
    assert main(["doctor", str(root)]) == 0
    assert config.with_name("hash-cache.json").is_file()


def test_migrating_a_library_does_not_remove_the_only_working_copy_on_error(tmp_path, monkeypatch):
    root, _, owner, config = legacy_library(tmp_path, "named")
    before = files(tmp_path)

    def failed_save(*args, **kwargs):
        raise OSError("write failed")

    monkeypatch.setattr(profiles, "write_json", failed_save)
    assert main(["library", "migrate", str(root), "--apply"]) == 1
    assert files(tmp_path) == before
    assert config.exists() and owner.exists()
