"""Read the local owner's file separately from any network API override."""

import hashlib
import os
import shlex
import time
from pathlib import Path

from .util import LBXError, read_json

MAX_VIEWER_KEYS = 24


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def credential_path(root, explicit=None):
    root = Path(root).resolve()
    return Path(explicit or os.getenv("LBX_CREDENTIALS") or root.with_name(root.name + ".owner.json"))


def owner_command(command, root, credentials, library_name=None):
    if library_name:
        return shlex.join(["lbx", library_name, command])
    args = ["lbx", "--root", str(root), command] if command == "access" else ["lbx", command, str(root)]
    if credentials:
        args.extend(["--credentials", str(credentials)])
    return shlex.join(args)


def read_owner(root, path):
    owner = read_json(path)
    identity = read_json(Path(root) / ".lbx/identity.json")
    if owner.get("site_id") != identity.get("site_id"):
        raise LBXError("These owner credentials belong to another collection")
    return owner


def permits(enabled, groups, names):
    return bool(enabled) and all(names.intersection(group) for group in groups)


def active(key):
    expiry = key.get("expires_at")
    return expiry is None or expiry > time.time()
