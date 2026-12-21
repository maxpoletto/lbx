"""Preview and apply local membership changes to album manifests."""

import sys
from collections import defaultdict
from pathlib import Path
from unicodedata import normalize

from .credentials import active
from .library import inventory
from .tree import permissions
from .util import LBXError, digest, read_json, write_json


def album_paths(root, albums, values):
    """Map shell and master-relative paths back to actual inventory names."""
    # Compare the whole path, including the root, in one Unicode form. Never
    # reconstruct a filename from the normalized text when opening a manifest.
    index = defaultdict(set)
    for album in albums:
        index[normalize("NFC", str(root / album))].add(album)

    selected = {}
    errors = []
    for value in values:
        try:
            path = Path(value).expanduser()
            candidates = {path.resolve()} if value else set()
            if value and not path.is_absolute() and ".." not in path.parts:
                candidates.add(root / path)
        except (OSError, RuntimeError, ValueError) as exc:
            errors.append(f"{value!r}: {exc}")
            continue
        matches = set()
        for candidate in candidates:
            matches.update(index.get(normalize("NFC", str(candidate)), ()))
        if not matches:
            errors.append(f"{value!r}: no album found under {root}")
        elif len(matches) > 1:
            errors.append(f"{value!r}: ambiguous album path ({', '.join(sorted(matches))})")
        else:
            selected[matches.pop()] = None
    if errors:
        raise LBXError("No changes saved.\n" + "\n".join(errors))
    return list(selected)


def input_paths(root, albums, paths, from0):
    if from0:
        if paths or sys.stdin.isatty():
            raise LBXError("Use --from0 with piped paths instead of positional paths")
        data = sys.stdin.read()
        if not data:
            return []
        if not data.endswith("\0"):
            raise LBXError("Incomplete input. Use --print0 or find -print0")
        paths = data[:-1].split("\0")
    return album_paths(root, albums, paths)


def updated_group(access, action, name, path):
    node = access.nodes[path]
    if not node["enabled"]:
        raise LBXError("Disabled album or ancestor")
    group = access.local_group(path)
    if action == "grant":
        for requirement in access.requirements(path):
            if requirement["path"] != path and name not in requirement["keys"]:
                raise LBXError(f"Key {name} blocked by {requirement['path'] or '.'}. Parent rules unchanged")
        if not group and node["acl"]:
            # Already covered by a parent. Don't add a narrower rule here.
            return None
        return None if name in group else [*group, name]
    if name not in group:
        if not group and node["acl"]:
            raise LBXError("Inherited access. Edit the defining parent explicitly")
        return None
    remaining = [item for item in group if item != name]
    if not remaining:
        raise LBXError("Cannot empty a private group. Change visibility explicitly with lbx album")
    return remaining


def preview(access, action, name, paths):
    if name not in access.keys:
        raise LBXError(f"Unknown key: {name}")
    if action == "grant" and name not in access.active:
        raise LBXError(f"Key {name} is revoked or expired")
    changes = {}
    errors = []
    for path in paths:
        try:
            group = updated_group(access, action, name, path)
        except LBXError as exc:
            errors.append(f"{path}: {exc}")
            continue
        if group is None:
            print(f"  {path}  no change", file=sys.stderr)
            continue
        changes[path] = group
        node = access.nodes[path]
        after = dict(node, acl=[*node["acl"][:-1], group])
        print(f"  {path}  {permissions(node, access.keys)} → {permissions(after, access.keys)}", file=sys.stderr)
        if not access.active.intersection(group):
            print("    No active keys would remain at this level.", file=sys.stderr)
    if errors:
        raise LBXError("No changes saved.\n" + "\n".join(errors))
    return changes


def apply_changes(tree, changes, owner_path, owner, name, action):
    # Recheck the whole selection before the first write, including parent rules.
    if read_json(owner_path) != owner or (action == "grant" and not active(owner["access"][name])):
        raise LBXError("Keys changed during editing. Review the batch again")
    current = inventory(tree.root, owner)
    if tree.identity != current.identity or tree.nodes != current.nodes:
        raise LBXError("Library changed during editing. Review the batch again")
    hashes = {node["path"]: node["manifest_hash"] for node in tree.nodes}
    completed = []
    try:
        for path, group in changes.items():
            manifest = tree.root / path / "manifest.json"
            if not manifest.parent.is_dir() or manifest.resolve() != manifest:
                raise LBXError(f"{path}: album path changed during editing")
            data = read_json(manifest) if manifest.exists() else {}
            if digest(data) != hashes[path]:
                raise LBXError(f"{path}: manifest changed during editing")
            data["visibility"] = "private"
            data["access"] = group
            write_json(manifest, data, mode=manifest.stat().st_mode & 0o777 if manifest.exists() else 0o644)
            completed.append(path)
    except (KeyboardInterrupt, LBXError, OSError) as exc:
        pending = list(changes)[len(completed) :]
        raise LBXError(
            f"Interrupted batch. Rerun to finish.\nSaved: {', '.join(completed) or 'none'}"
            f"\nPending: {', '.join(pending)}\n{exc}"
        ) from exc
