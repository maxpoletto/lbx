"""A portable master holds private state. Local names point to masters."""

import os
import re
from pathlib import Path

from .urls import server_origin
from .util import LBXError, clean_path, read_json, valid_identity, valid_site_id, write_json


def private_path(root, filename):
    folder = root / ".lbx"
    path = folder / filename
    if folder.is_symlink() or path.is_symlink():
        raise LBXError(f"{path}: symlinks are not supported")
    return path


def config_path(root):
    return private_path(root, "config.json")


def cache_path(root):
    return private_path(root, "hash-cache.json")


def install(root, manifest, profile):
    """Create the private directory exclusively before marking the master initialized."""
    path = config_path(root)
    target = root / "manifest.json"
    mode = target.stat().st_mode & 0o777 if target.exists() else 0o644
    path.parent.mkdir(mode=0o700, parents=True)
    site_id = profile["site_id"]
    try:
        write_json(path, profile, private=True)
        write_json(target, dict(manifest, site_id=site_id), mode=mode)
    except (OSError, KeyboardInterrupt):
        if manifest_id(root) != site_id:
            path.unlink(missing_ok=True)
            path.parent.rmdir()
        raise
    return path


def manifest_id(root):
    path = root / "manifest.json"
    if path.is_symlink():
        raise LBXError(f"{path}: symlinks are not supported")
    if not path.is_file():
        return None
    manifest = read_json(path)
    if not isinstance(manifest, dict):
        raise LBXError(f"{path}: expected a manifest object")
    if "site_id" in manifest and not valid_site_id(manifest["site_id"]):
        raise LBXError(f"{path}: invalid site_id")
    return manifest.get("site_id")


def identity_id(root):
    site_id = manifest_id(root)
    if not site_id:
        raise LBXError(f"No site_id in {root / 'manifest.json'}. Check the mount or run lbx init for a new library")
    return site_id


def validate_profile(profile, site_id, path):
    if not valid_identity(profile) or profile["site_id"] != site_id:
        raise LBXError(f"Invalid or mismatched library profile: {path}")
    if (
        not isinstance(profile.get("api_key"), str)
        or not isinstance(profile.get("server"), str)
        or not isinstance(profile.get("access"), dict)
    ):
        raise LBXError(f"Incomplete library profile: {path}")


def for_root(root, expected=None):
    site_id = identity_id(root)
    if expected is not None and site_id != expected:
        raise LBXError("Master and registration disagree. Check the mount or use lbx library set")
    path = config_path(root)
    if not path.is_file():
        raise LBXError(f"Missing private profile {path}. Restore it from backup or run lbx library migrate {root}")
    profile = read_json(path)
    validate_profile(profile, site_id, path)
    return profile


def directory():
    return Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config").resolve() / "lbx/libraries"


def registration_path(site_id):
    if not valid_site_id(site_id):
        raise LBXError("Invalid library site_id")
    return directory() / site_id / "config.json"


def register(site_id, name, root):
    path = registration_path(site_id)
    if path.parent.is_symlink() or path.is_symlink() or path.resolve().is_relative_to(root):
        raise LBXError(f"Choose a local configuration directory outside the master: {path}")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_json(path, {"name": name, "root": str(root)}, private=True)


def registrations():
    """The directory name pins each alias to the expected drive's public ID."""
    for path in sorted(directory().glob("*/config.json")):
        item = read_json(path)
        site_id = path.parent.name
        if isinstance(item, dict) and "secret" in item:
            # Unmigrated profiles must never be overwritten by alias commands.
            continue
        if (
            not valid_site_id(site_id)
            or not isinstance(item, dict)
            or set(item) != {"name", "root"}
            or not isinstance(item["name"], str)
            or not isinstance(item["root"], str)
            or not Path(item["root"]).is_absolute()
            or path.is_symlink()
            or path.parent.is_symlink()
        ):
            raise LBXError(f"Invalid library registration: {path}")
        yield dict(item, site_id=site_id)


def mounted_libraries():
    """Resolve available masters without requiring every drive to be mounted."""
    for item in registrations():
        try:
            profile = for_root(Path(item["root"]), item["site_id"])
        except (LBXError, OSError):
            profile = None
        yield item, profile


def named(name):
    matches = [item for item in registrations() if item["name"] == name]
    if len(matches) != 1:
        raise LBXError(f"Expected one library named {name!r}. Run lbx library list.")
    return matches[0]


def check_name(name, commands):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name) or name in (*commands, "help"):
        raise LBXError("Use a short library name distinct from commands, e.g. my-photos")
    if any(item["name"] == name for item in registrations()):
        raise LBXError(f"A library named {name!r} is already registered")


def manage(args):
    action = args.operation
    if action == "migrate":
        from .migration import migrate

        return migrate(args.root, apply=args.apply)
    if action == "list":
        for item, profile in sorted(mounted_libraries(), key=lambda pair: pair[0]["name"]):
            print(item["name"], item["root"], profile["server"] if profile else "(unavailable)", sep="  ")
        return
    if action == "add":
        check_name(args.name, args.commands)
        root = args.root.resolve()
        profile = for_root(root)
        if registration_path(profile["site_id"]).exists():
            raise LBXError("Already named. Use lbx library set to update this library")
    else:
        item = named(args.name)
        site_id = item["site_id"]
        root = Path(item["root"])
        if action == "rename":
            check_name(args.new_name, args.commands)
            return register(site_id, args.new_name, root)
        if action == "forget":
            registration_path(site_id).unlink()
            print("Name removed. The master still works by path.")
            return
        if args.root:
            root = args.root.resolve()
        profile = for_root(root, site_id)
    if args.server:
        profile["server"] = server_origin(args.server)
        write_json(config_path(root), profile, private=True)
    if action == "add" or args.root:
        register(profile["site_id"], args.name, root)


def discover(start):
    for folder in (start, *start.parents):
        if manifest_id(folder) or (folder / ".lbx").is_dir():
            return folder
    raise LBXError("Select a library by name or --root DIR, or run inside a master library")


def select(args):
    """Resolve a master once for all commands. Never create a missing mount."""
    if "" in (args.library_name, args.master, args.remote):
        raise LBXError("Library selectors cannot be empty")
    if args.remote:
        if (
            args.command not in {"tree", "status"}
            and not (args.command == "access" and args.action in {"list", "inspect"})
        ) or any(getattr(args, option, None) for option in ("root", "data", "server")):
            raise LBXError("--server selects a read-only report. Choose a local master for edits and sync.")
        return
    explicit = args.library_name or args.master
    if args.command == "serve" and not explicit:
        return
    if args.command not in {"tree", "doctor", "benchmark", "estimate", "status", "sync", "album", "access", "serve"}:
        if explicit:
            raise LBXError(f"{args.command} does not accept a master selector")
        return
    if args.command == "tree" and args.data:
        if explicit:
            raise LBXError("Choose only one master")
        return
    if args.command == "album" and not explicit:
        # The editor can also prepare manifests before initialization.
        args.directory = args.directory or Path.cwd()
        return
    if explicit and getattr(args, "root", None):
        raise LBXError("Select only one master")
    if args.library_name:
        item = named(args.library_name)
        root = Path(item["root"])
        profile = for_root(root, item["site_id"])
    else:
        root = Path(args.master or getattr(args, "root", None) or discover(Path.cwd())).resolve()
        profile = for_root(root)
    args.root = root
    args.profile = profile
    if args.command == "album":
        target = args.directory or Path(".")
        if target != Path("."):
            clean_path(str(target))
        args.directory = root / target
    if args.library_name and hasattr(args, "server"):
        if args.server and server_origin(args.server) != profile["server"]:
            raise LBXError("Use lbx library set to change the registered server")
        args.server = profile["server"]
