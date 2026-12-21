"""Explicit, offline import of a master with a legacy .lbx identity."""

from pathlib import Path

from . import profiles
from .library import validate_manifest
from .urls import server_origin
from .util import LBXError, read_json, valid_identity, write_json


def read_legacy(path):
    if path.is_symlink():
        raise LBXError(f"Cannot migrate a symlink: {path}")
    data = read_json(path)
    if not isinstance(data, dict):
        raise LBXError(f"Expected a JSON object in {path}")
    return data


def migrate(root, *, credentials=None, apply=False):
    root = root.resolve()
    manifest_path = root / "manifest.json"
    manifest = read_legacy(manifest_path)
    validate_manifest(manifest, root=True, album=False)
    if "site_id" in manifest:
        profiles.for_root(root)
        print("This library already uses a private profile.")
        return

    old = root / ".lbx"
    if old.is_symlink():
        raise LBXError(f"Cannot migrate a symlink: {old}")
    identity_path = old / "identity.json"
    identity = read_legacy(identity_path)
    if not valid_identity(identity) or set(identity) != {"site_id", "secret"}:
        raise LBXError(f"Invalid identity: {identity_path}")
    site_id = identity["site_id"]
    config = profiles.config_path(site_id)
    if config.parent.is_symlink() or config.resolve().is_relative_to(root):
        raise LBXError("The private profile directory must be outside the master")
    previous = read_legacy(config) if config.exists() else None
    sibling = root.with_name(root.name + ".owner.json")
    named_owner = config.with_name("owner.json")
    if previous is not None:
        if (
            set(previous) != {"site_id", "root", "name", "credentials", "server"}
            or previous["site_id"] != site_id
            or not all(isinstance(v, str) and v for v in previous.values())
            or Path(previous["root"]).resolve() != root
        ):
            raise LBXError(f"Conflicting library profile: {config}")
        default = Path(previous["credentials"])
    else:
        default = sibling
    path = (credentials or default).absolute()
    if path.resolve().is_relative_to(root):
        raise LBXError("Use the original owner file outside the master")
    if not path.is_file():
        raise LBXError(f"Missing owner file {path}. Supply its location with --credentials FILE")
    owner = read_legacy(path)
    if (
        owner.get("site_id") != site_id
        or not isinstance(owner.get("api_key"), str)
        or len(owner["api_key"]) < 32
        or not isinstance(owner.get("server"), str)
        or not isinstance(owner.get("access", {}), dict)
        or owner.keys() - {"site_id", "api_key", "access", "server"}
    ):
        raise LBXError(f"Invalid or mismatched owner file: {path}")

    profile = {**identity, **owner}
    if previous:
        profile.update(name=previous["name"], root=str(root), server=previous["server"])
    profile["server"] = server_origin(profile["server"])
    obsolete = {identity_path: identity}
    if path in (sibling, named_owner):
        obsolete[path] = owner
    cache = old / "hash-cache.json"
    destination = profiles.cache_path(site_id)
    if cache.is_file() and not destination.exists():
        try:
            obsolete[cache] = read_legacy(cache)
        except LBXError:
            print(f"Leaving unreadable cache in place. LBX will rebuild it: {cache}")

    print(f"Master  {root}")
    print(f"Private profile  {config}")
    print(f"Owner file  {path}")
    print(f"Server  {profile['server']}")
    print(f"Add site_id to {manifest_path}")
    if path not in obsolete:
        print(f"Keep custom owner file  {path}")
    if cache in obsolete:
        print(f"Move hash cache to {destination}")
    for item in obsolete:
        print(f"Remove after verification  {item}")
    if not apply:
        print("Preview only. Back up these files and repeat with --apply to migrate locally.")
        return

    if any(read_legacy(p) != data for p, data in ((manifest_path, manifest), (path, owner), (identity_path, identity))):
        raise LBXError("Migration inputs changed. Review again")
    profiles.install(root, manifest, profile, previous=previous)
    if profiles.for_root(root) != profile or read_json(manifest_path) != dict(manifest, site_id=site_id):
        raise LBXError("Cannot verify migration. Old files retained")
    if cache in obsolete:
        if destination.exists():
            raise LBXError("Profile installed. Cache changed during migration. Old files retained")
        write_json(destination, obsolete[cache], private=True)
    for item, data in obsolete.items():
        if read_legacy(item) != data:
            raise LBXError(f"Profile installed. Changed file retained: {item}")
        item.unlink()
    if any(old.iterdir()):
        print(f"Kept remaining files in {old}")
    else:
        old.rmdir()
    print(f"Migrated. Back up {config} with your master.")
