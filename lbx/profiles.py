"""Private local state, indexed by the public ID in a master's root manifest."""

import os
import re
from pathlib import Path

from .urls import server_origin
from .util import LBXError, clean_path, read_json, valid_identity, valid_site_id, write_json


def directory():
    return Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config").resolve() / "lbx/libraries"


def config_path(site_id):
    if not valid_site_id(site_id):
        raise LBXError("Invalid library site_id")
    return directory() / site_id / "config.json"


def cache_path(site_id):
    return config_path(site_id).with_name("hash-cache.json")


def prepare_directory(site_id, root):
    folder = config_path(site_id).parent
    if folder.resolve().is_relative_to(root):
        raise LBXError("Keep profiles outside the master library")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder.chmod(0o700)
    return folder


def install(root, manifest, profile, *, previous=None):
    """Write the private profile before giving the master its public ID."""
    site_id = profile["site_id"]
    path = config_path(site_id)
    if path.exists() and (previous is None or read_json(path) != previous):
        raise LBXError(f"Cannot overwrite private profile: {path}")
    target = root / "manifest.json"
    mode = target.stat().st_mode & 0o777 if target.exists() else 0o644
    prepare_directory(site_id, root)
    write_json(path, profile, private=True)
    try:
        write_json(target, dict(manifest, site_id=site_id), mode=mode)
    except (OSError, KeyboardInterrupt):
        if manifest_id(root) == site_id:
            raise
        if previous is None:
            path.unlink(missing_ok=True)
        else:
            write_json(path, previous, private=True)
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
        if (root / ".lbx/identity.json").is_file():
            raise LBXError(f"Run lbx library migrate on {root} to import this library")
        raise LBXError(f"No site_id in {root / 'manifest.json'}. Check the mount or run lbx init for a new library")
    return site_id


def load(site_id):
    path = config_path(site_id)
    if not path.is_file():
        raise LBXError(f"Missing private profile {path}. Restore it from backup")
    profile = read_json(path)
    if not valid_identity(profile) or profile["site_id"] != site_id:
        raise LBXError(f"Invalid or mismatched library profile: {path}")
    if (
        not isinstance(profile.get("api_key"), str)
        or not isinstance(profile.get("server"), str)
        or (profile.get("name") and not isinstance(profile.get("root"), str))
    ):
        raise LBXError(f"Incomplete library profile: {path}")
    return profile


def for_root(root):
    profile = load(identity_id(root))
    if profile.get("name") and Path(profile["root"]) != root:
        raise LBXError("Master and registration disagree. Check lbx library list and lbx library set")
    return profile


def profiles():
    """Enumerate names without requiring the corresponding photo volumes."""
    for path in sorted(directory().glob("*/config.json")):
        profile = read_json(path)
        if (
            not isinstance(profile, dict)
            or not valid_site_id(path.parent.name)
            or profile.get("site_id") != path.parent.name
        ):
            raise LBXError(f"Invalid library profile: {path}")
        if profile.get("name"):
            yield profile


def named(name):
    matches = [item for item in profiles() if item["name"] == name]
    if len(matches) != 1:
        raise LBXError(f"Expected one library named {name!r}. Run lbx library list.")
    profile = matches[0]
    if "credentials" in profile:
        raise LBXError(f"Run lbx library migrate on {profile['root']} to import this library")
    return load(profile["site_id"])


def check_name(name, commands):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name) or name in (*commands, "help"):
        raise LBXError("Use a short library name distinct from commands, e.g. my-photos")
    if any(item["name"] == name for item in profiles()):
        raise LBXError(f"A library named {name!r} is already registered")


def manage(args):
    action = args.operation
    if action == "migrate":
        from .migration import migrate

        return migrate(args.root, credentials=args.credentials, apply=args.apply)
    if action == "list":
        for item in sorted(profiles(), key=lambda item: item["name"]):
            print(item["name"], item["root"], item["server"], sep="  ")
        return
    if action == "add":
        check_name(args.name, args.commands)
        root = args.root.resolve()
        profile = load(identity_id(root))
        if profile.get("name"):
            raise LBXError("Already named. Use lbx library set to update this library")
        profile.update(name=args.name, root=str(root))
    else:
        profile = named(args.name)
        if action == "rename":
            check_name(args.new_name, args.commands)
            profile["name"] = args.new_name
        elif action == "forget":
            del profile["name"], profile["root"]
        elif action == "set":
            root = (args.root or Path(profile["root"])).resolve()
            if identity_id(root) != profile["site_id"]:
                raise LBXError("The selected master belongs to a different library")
            profile["root"] = str(root)
    if getattr(args, "server", None):
        profile["server"] = server_origin(args.server)
    write_json(config_path(profile["site_id"]), profile, private=True)
    if action == "forget":
        print("Name removed. The private profile still works by path.")


def discover(start):
    for folder in (start, *start.parents):
        if manifest_id(folder) or (folder / ".lbx/identity.json").is_file():
            return folder
    raise LBXError("Select a library by name or --root DIR, or run inside a master library")


def select(args):
    """Resolve a master once for all commands. Never create a missing mount."""
    if "" in (args.library_name, args.master, args.remote):
        raise LBXError("Library selectors cannot be empty")
    if args.remote:
        if (
            args.command not in {"tree", "status"}
            and not (args.command == "access" and args.action in {"list", "show"})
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
        profile = named(args.library_name)
        root = Path(profile["root"])
        if identity_id(root) != profile["site_id"]:
            raise LBXError("Master and registration disagree. Check lbx library list and lbx library set")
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
    if profile.get("name") and hasattr(args, "server"):
        if args.server and server_origin(args.server) != profile["server"]:
            raise LBXError("Use lbx library set to change the registered server")
        args.server = profile["server"]
