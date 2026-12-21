"""Moving the last home-directory profile onto a photo volume."""

import pytest

from lbx import profiles
from lbx.cli import main
from lbx.util import new_identity, read_json, write_json


def home_profile(tmp_path, named=True):
    root = tmp_path / "exports"
    profile = dict(
        new_identity(),
        server="https://photos.example",
        api_key="api-" + "x" * 40,
        access={"family": {"token": "viewer-" + "y" * 40, "expires_at": None}},
    )
    manifest = {"name": "Example", "version": "1", "site_id": profile["site_id"]}
    write_json(root / "manifest.json", manifest)
    old = profiles.registration_path(profile["site_id"])
    registration = {"name": "my-photos", "root": str(root)} if named else {}
    write_json(old, dict(profile, **registration), private=True)
    write_json(old.with_name("hash-cache.json"), {"path": "cached caption"}, private=True)
    return root, old, profile


def files(directory):
    return {path: path.read_bytes() for path in directory.rglob("*") if path.is_file()}


@pytest.mark.parametrize("named", [True, False])
def test_move_profile_preserves_every_key_and_leaves_only_a_name(tmp_path, capsys, named):
    root, old, profile = home_profile(tmp_path, named)
    args = ["library", "migrate", str(root)]
    previous = files(tmp_path)
    assert main(args) == 0
    preview = capsys.readouterr().out
    assert "--apply" in preview and str(old) in preview and str(root / ".lbx/config.json") in preview
    assert files(tmp_path) == previous
    assert main([*args, "--apply"]) == 0
    applied = capsys.readouterr()
    for secret in (profile["secret"], profile["api_key"], profile["access"]["family"]["token"]):
        assert secret not in preview + applied.out + applied.err
    assert (root / "manifest.json").read_bytes() == previous[root / "manifest.json"]
    new = root / ".lbx/config.json"
    assert read_json(new) == profile
    assert new.stat().st_mode & 0o777 == 0o600
    assert new.parent.stat().st_mode & 0o777 == 0o700
    assert read_json(root / ".lbx/hash-cache.json") == {"path": "cached caption"}
    assert not old.with_name("hash-cache.json").exists()
    if named:
        assert read_json(old) == {"name": "my-photos", "root": str(root)}
        assert main(["my-photos", "tree"]) == 0
    else:
        assert not old.exists()
    assert main(["tree", str(root)]) == 0
    after = files(tmp_path)
    assert main([*args, "--apply"]) == 0
    assert files(tmp_path) == after


@pytest.mark.parametrize("issue", ["wrong ID", "other root", "existing profile", "symlink", "unknown setting"])
def test_migration_refuses_conflicting_inputs_without_writes(tmp_path, issue):
    root, old, profile = home_profile(tmp_path)
    if issue == "wrong ID":
        write_json(old, dict(read_json(old), site_id="1" * 32))
    elif issue == "other root":
        write_json(old, dict(read_json(old), root=str(tmp_path / "other")))
    elif issue == "existing profile":
        write_json(root / ".lbx/config.json", dict(profile, server="https://other.example"))
    elif issue == "symlink":
        (root / ".lbx").symlink_to(tmp_path / "outside")
    else:
        write_json(old, dict(read_json(old), something="precious"))
    before = files(tmp_path)
    assert main(["library", "migrate", str(root), "--apply"]) == 1
    assert files(tmp_path) == before


def test_interruption_before_replacing_the_old_profile_can_be_retried(tmp_path, monkeypatch):
    root, old, profile = home_profile(tmp_path)
    before = old.read_bytes()
    args = ["library", "migrate", str(root), "--apply"]

    def interrupt(*args, **kwargs):
        raise OSError("read only")

    with monkeypatch.context() as patch:
        patch.setattr(profiles, "register", interrupt)
        assert main(args) == 1
    assert old.read_bytes() == before
    assert read_json(root / ".lbx/config.json") == profile
    assert main(args) == 0
    assert main(["my-photos", "access", "list"]) == 0


def test_failed_profile_copy_keeps_home_credentials_and_cache(tmp_path, monkeypatch):
    from lbx import migration

    root, old, _ = home_profile(tmp_path)
    args = ["library", "migrate", str(root), "--apply"]
    before = files(tmp_path)

    def fail(*args, **kwargs):
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(migration, "write_json", fail)
        assert main(args) == 1
    assert files(tmp_path) == before
    assert main(["library", "forget", "my-photos"]) == 1
    assert old.read_bytes() == before[old]
    assert main(args) == 0
