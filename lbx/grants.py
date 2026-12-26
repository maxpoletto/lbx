"""Preview and apply local directory access changes."""

import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from unicodedata import normalize

from .access import Access
from .credentials import active
from .library import Inventory, effective_access, inventory, local_hidden
from .tree import album_counts, permissions
from .util import LBXError, digest, read_json, write_json

SWITCHES = {"show": False, "hide": True}


def directory_paths(root, directories, values):
    """Map shell and master-relative paths back to actual inventory names."""
    # Compare the whole path, including the root, in one Unicode form. Never
    # reconstruct a filename from the normalized text when opening a manifest.
    index = defaultdict(set)
    for path in directories:
        index[normalize("NFC", str(root / path))].add(path)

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
            errors.append(f"{value!r}: no album or collection found under {root}")
        elif len(matches) > 1:
            errors.append(f"{value!r}: ambiguous album path ({', '.join(sorted(matches))})")
        else:
            selected[matches.pop()] = None
    if errors:
        raise LBXError("No changes saved.\n" + "\n".join(errors))
    return list(selected)


def input_paths(root, directories, paths, from0):
    if from0:
        if paths or sys.stdin.isatty():
            raise LBXError("Use --from0 with piped paths instead of positional paths")
        data = sys.stdin.read()
        if not data:
            return []
        if not data.endswith("\0"):
            raise LBXError("Incomplete input. Use --print0 or find -print0")
        paths = data[:-1].split("\0")
    return directory_paths(root, directories, paths)


def updated_group(access, action, name, path):
    node = access.nodes[path]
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
        return None
    return [item for item in group if item != name]


def set_local_group(data, group):
    """Clearing the final requirement must never make a directory public."""
    if group:
        data.update(visibility="private", access=group)
    else:
        data.pop("visibility", None)
        data.pop("access", None)
        data["hidden"] = True


def report_changes(tree, changes, keys):
    """Show direct edits and their inherited effects once per affected album."""
    site = changes.get("", tree.manifests[""])
    projected = {}
    hidden = {}
    visible = {}
    for node in tree.nodes:
        path = node["path"]
        album = node["kind"] == "album"
        manifest = changes.get(path, tree.manifests[path])
        parent = projected.get(node["parent"])
        after = projected[path] = effective_access(manifest, parent, site, album=album)
        if path in changes:
            print(f"  {path or '.'}  {permissions(node, keys)} → {permissions(after, keys)}", file=sys.stderr)
        if album and not node.get("excluded") and node["enabled"] != after["enabled"]:
            affected = visible if after["enabled"] else hidden
            affected[path] = permissions(after if after["enabled"] else node, keys)
    for affected, description in ((hidden, "Warning: hiding"), (visible, "Showing")):
        if affected:
            count = sum(len(files) for album, files, _ in tree.albums if album["path"] in affected)
            print(
                f"{description} {album_counts(len(affected), count, mixed=bool(tree.videos))} after sync",
                file=sys.stderr,
            )
            for path, permission in affected.items():
                if path not in changes:
                    print(f"    {path}  {permission}", file=sys.stderr)
    return len(hidden)


@dataclass
class AccessEdit:
    """Keep picker eligibility and the batch preview on the same rules."""

    tree: Inventory
    access: Access
    action: str
    name: str | None = None

    def __post_init__(self):
        if self.action in SWITCHES:
            return
        if self.name not in self.access.keys:
            raise LBXError(f"Unknown key: {self.name}")
        if self.action == "grant" and self.name not in self.access.active:
            raise LBXError(f"Key {self.name} is revoked or expired")

    @property
    def label(self):
        return f"{self.action} {self.name}" if self.name else self.action

    def change(self, path, selected):
        data = self.tree.manifests[path]
        if self.access.nodes[path].get("excluded"):
            raise LBXError("Excluded from sync. Use lbx album to change the selection")
        if self.action in SWITCHES:
            hidden = SWITCHES[self.action]
            node = self.access.nodes[path]
            if not hidden:
                parent = node["parent"]
                while parent is not None:
                    if parent not in selected and self.tree.manifests[parent].get("hidden", False):
                        raise LBXError(f"Blocked by hidden collection {parent or '.'}. Include it to show both")
                    parent = self.access.nodes[parent]["parent"]
            if local_hidden(data, self.tree.manifests[""], album=node["kind"] == "album") == hidden:
                return None
            return dict(data, hidden=hidden)

        group = updated_group(self.access, self.action, self.name, path)
        if group is None:
            return None
        updated = data.copy()
        set_local_group(updated, group)
        return updated

    def preview(self, paths):
        changes = {}
        errors = []
        selected = set(paths)
        for path in paths:
            try:
                data = self.change(path, selected)
            except LBXError as exc:
                errors.append(f"{path or '.'}: {exc}")
                continue
            if data is None:
                print(f"  {path or '.'}  no change to local settings", file=sys.stderr)
                continue
            if self.action == "remove" and data.get("access") and not self.access.active.intersection(data["access"]):
                print(f"  {path or '.'}: no active keys would remain at this level.", file=sys.stderr)
            changes[path] = data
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
        for path, updated in changes.items():
            manifest = tree.root / path / "manifest.json"
            if not manifest.parent.is_dir() or manifest.resolve() != manifest:
                raise LBXError(f"{path}: directory changed during editing")
            data = read_json(manifest) if manifest.exists() else {}
            if digest(data) != hashes[path]:
                raise LBXError(f"{path}: manifest changed during editing")
            write_json(manifest, updated, mode=manifest.stat().st_mode & 0o777 if manifest.exists() else 0o644)
            completed.append(path)
    except (KeyboardInterrupt, LBXError, OSError) as exc:
        pending = list(changes)[len(completed) :]
        raise LBXError(
            f"Interrupted batch. Rerun to finish.\nSaved: {', '.join(completed) or 'none'}"
            f"\nPending: {', '.join(pending)}\n{exc}"
        ) from exc
