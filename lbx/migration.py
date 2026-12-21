"""One-time move of a private profile from the owner's home to the master."""

from . import profiles
from .util import LBXError, read_json, write_json


def check_path(path):
    if path.is_symlink() or path.parent.is_symlink():
        raise LBXError(f"Cannot migrate a symlink: {path}")


def check_copy(path, data):
    if path.exists() and read_json(path) != data:
        raise LBXError(f"Conflicting file. No replacement made: {path}")


def migrate(root, *, apply=False):
    root = root.resolve()
    site_id = profiles.identity_id(root)
    source = profiles.registration_path(site_id)
    target = profiles.config_path(root)
    check_path(source)
    if source.resolve().is_relative_to(root):
        raise LBXError("The old profile must be outside the master")
    original = read_json(source) if source.exists() else {}
    if not isinstance(original, dict):
        raise LBXError(f"Expected a profile at {source}")
    if target.exists() and original.keys() <= {"name", "root"}:
        profiles.for_root(root)
        print(f"Already using {target}")
        return
    if not original:
        raise LBXError(f"Missing profile {source}. Run this on the computer holding the keys")

    profile = original.copy()
    name = profile.pop("name", None)
    old_root = profile.pop("root", None)
    if ("name" in original or "root" in original) and (not isinstance(name, str) or not name or old_root != str(root)):
        raise LBXError(f"Check the registered name and master path in {source}")
    profiles.validate_profile(profile, site_id, source)
    if set(profile) != {"site_id", "secret", "server", "api_key", "access"}:
        raise LBXError(f"Unexpected profile settings in {source}")
    check_copy(target, profile)

    old_cache = source.with_name("hash-cache.json")
    cache = profiles.cache_path(root)
    check_path(old_cache)
    cached = None
    if old_cache.is_file():
        try:
            cached = read_json(old_cache)
        except LBXError:
            print(f"Keeping unreadable cache at {old_cache}. LBX will rebuild it.")
        if cached is not None:
            check_copy(cache, cached)

    print(f"Move private profile  {source}\n                   to  {target}")
    if name:
        print(f"Keep only the local name {name} and master path in {source}")
    if cached is not None:
        print(f"Move hash cache to  {cache}")
    if not apply:
        print("Preview only. Back up the profile and repeat with --apply.")
        return

    # An interrupted move can resume when the copies agree. Keep the original
    # credentials until the master can be read through the normal CLI path.
    if profiles.identity_id(root) != site_id or read_json(source) != original:
        raise LBXError("Migration inputs changed. Review the files again")
    target.parent.mkdir(mode=0o700, exist_ok=True)
    if not target.exists():
        write_json(target, profile, private=True)
    if profiles.for_root(root) != profile:
        raise LBXError("Cannot verify the new profile. Original retained")
    if cached is not None:
        if not cache.exists():
            write_json(cache, cached, private=True)
        if read_json(cache) != cached or read_json(old_cache) != cached:
            raise LBXError("Cache changed. Original retained")
        old_cache.unlink()
    if read_json(source) != original or profiles.for_root(root) != profile:
        raise LBXError("Profile changed during migration. Original retained")
    if name:
        profiles.register(site_id, name, root)
    else:
        source.unlink()
    print(f"Migrated. Include {target} in private backups.")
