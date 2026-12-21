"""Local registration and selection of master libraries."""

import os
import re
from pathlib import Path

from .credentials import credential_path, read_owner
from .urls import server_origin
from .util import LBXError, clean_path, read_json, valid_identity, write_json


def directory():
    return Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config").resolve() / "lbx/libraries"


def config_path(site_id):
    return directory() / site_id / "config.json"


def cache_path(site_id):
    return config_path(site_id).with_name("hash-cache.json")


def identity_id(root):
    identity = read_json(root / ".lbx/identity.json")
    if not valid_identity(identity):
        raise LBXError(f"Invalid library identity in {root}")
    return identity["site_id"]


def profiles():
    for path in sorted(directory().glob("*/config.json")):
        profile = read_json(path)
        if profile.get("site_id") != path.parent.name or not re.fullmatch("[a-f0-9]{32}", path.parent.name):
            raise LBXError(f"Invalid library profile: {path}")
        yield profile


def named(name):
    matches = [item for item in profiles() if item["name"] == name]
    if len(matches) != 1:
        raise LBXError(f"Expected one library named {name!r}. Run lbx library list.")
    return matches[0]


def check_name(name, commands):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name) or name in (*commands, "help"):
        raise LBXError("Use a short library name distinct from commands, e.g. my-photos")
    if any(item["name"] == name for item in profiles()):
        raise LBXError(f"A library named {name!r} is already registered")


def prepare_directory(site_id, root):
    folder = config_path(site_id).parent
    if folder.resolve().is_relative_to(root):
        raise LBXError("Keep profiles outside the master library")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder.chmod(0o700)
    return folder


def save(name, root, credentials, server, *, expected_id=None):
    root = root.resolve()
    site_id = identity_id(root)
    path = config_path(site_id)
    if expected_id is None and path.exists():
        raise LBXError("Already registered. Use lbx library set to update this library")
    if expected_id is not None and site_id != expected_id:
        raise LBXError("The selected master belongs to a different library")
    credentials = credential_path(root, credentials).resolve()
    if credentials.is_relative_to(root):
        raise LBXError("Keep credentials outside the master library")
    owner = read_owner(root, credentials)
    origin = server_origin(server or owner["server"])
    prepare_directory(site_id, root)
    write_json(
        path,
        {"site_id": site_id, "name": name, "root": str(root), "credentials": str(credentials), "server": origin},
        private=True,
    )


def manage(args):
    action = args.operation
    if action == "list":
        for item in sorted(profiles(), key=lambda item: item["name"]):
            print(item["name"], item["root"], item["server"], sep="  ")
        return
    if action == "add":
        check_name(args.name, args.commands)
        save(args.name, args.root, args.credentials, args.server)
        return
    profile = named(args.name)
    path = config_path(profile["site_id"])
    if action == "rename":
        check_name(args.new_name, args.commands)
        write_json(path, dict(profile, name=args.new_name), private=True)
    elif action == "forget":
        path.unlink()
        print(f"Registration removed. Owner file retained at {profile['credentials']}")
    elif action == "set":
        save(
            args.name,
            args.root or Path(profile["root"]),
            args.credentials or profile["credentials"],
            args.server or profile["server"],
            expected_id=profile["site_id"],
        )


def discover(start):
    for folder in (start, *start.parents):
        if (folder / ".lbx/identity.json").is_file():
            return folder
    raise LBXError("Select a library by name or --root DIR, or run inside a master library")


def select(args):
    """Resolve a master once for all commands. Never create a missing mount."""
    if "" in (args.library_name, args.master, args.remote):
        raise LBXError("Library selectors cannot be empty")
    if args.master:
        args.master = Path(args.master)
    if args.remote:
        if (
            args.command not in {"tree", "status"}
            and not (args.command == "access" and args.action in {"list", "show"})
        ) or any(getattr(args, option, None) for option in ("root", "data", "server", "credentials")):
            raise LBXError("--server selects a read-only report. Choose a local master for edits and sync.")
        return
    explicit = args.library_name or args.master
    if args.command not in {"tree", "doctor", "benchmark", "estimate", "status", "sync", "album", "access"}:
        if explicit:
            raise LBXError(f"{args.command} does not accept a master selector")
        return
    if args.command == "tree" and args.data:
        if explicit:
            raise LBXError("Choose a master or --data, not both")
        return
    if args.command == "album" and not explicit:
        # Album editing also works on a tree before initialization.
        args.directory = args.directory or Path.cwd()
        try:
            root = discover(args.directory.absolute())
        except LBXError:
            return
    else:
        if explicit and getattr(args, "root", None):
            raise LBXError("Select only one master")
        if args.library_name:
            root = Path(named(args.library_name)["root"])
        else:
            root = args.master or getattr(args, "root", None) or discover(Path.cwd())
        root = root.resolve()
        if args.command == "album":
            target = args.directory or Path(".")
            if target != Path("."):
                clean_path(str(target))
            args.directory = root / target
    args.root = root
    site_id = identity_id(root)
    config = config_path(site_id)
    if not config.exists() and not args.library_name:
        return
    profile = read_json(config)
    if (
        profile["site_id"] != site_id
        or Path(profile["root"]) != root
        or (args.library_name and profile["name"] != args.library_name)
    ):
        raise LBXError("Master and registration disagree. Check lbx library list and lbx library set")
    if args.credentials and args.credentials.resolve() != Path(profile["credentials"]):
        raise LBXError("Use lbx library set to change registered credentials")
    args.credentials = Path(profile["credentials"])
    if hasattr(args, "server"):
        if args.server and server_origin(args.server) != profile["server"]:
            raise LBXError("Use lbx library set to change the registered server")
        args.server = profile["server"]
