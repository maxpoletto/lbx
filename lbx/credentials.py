"""Viewer keys and owner command hints."""

import hashlib
import shlex
import time

MAX_VIEWER_KEYS = 24


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def owner_command(command, root, library_name=None):
    if library_name:
        return shlex.join(["lbx", library_name, command])
    if command in {"access", "serve"}:
        return shlex.join(["lbx", "--root", str(root), command])
    return shlex.join(["lbx", command, str(root)])


def permits(enabled, groups, names):
    return bool(enabled) and all(names.intersection(group) for group in groups)


def active(key):
    expiry = key.get("expires_at")
    return expiry is None or expiry > time.time()
