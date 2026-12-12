"""Local album metadata editing. Only manifests and directory entries are needed."""

import os
import sys
from dataclasses import dataclass
from pathlib import Path

from .library import EXTENSIONS, included_by_filters, validate_manifest
from .util import LBXError, clean_path, read_json


@dataclass
class Album:
    root: Path
    directory: Path
    manifest: dict
    inherited_tags: set[str]
    inherited_sort: str
    photos: list[str]


def load_album(directory):
    directory = Path(os.path.abspath(directory))
    if not directory.is_dir():
        raise LBXError(f"{directory}: expected an existing album directory")

    # Walk up from the album so the closest filter and sort settings win.
    filters, tags, sort = [], set(), None
    for folder in (directory, *directory.parents):
        path = folder / "manifest.json"
        if folder.is_symlink() or path.is_symlink():
            raise LBXError(f"{folder}: symlinks are not supported")
        data = read_json(path) if path.exists() else {}
        is_root = (folder / ".lbx/identity.json").is_file() or (isinstance(data, dict) and "version" in data)
        if is_root and folder == directory:
            raise LBXError("Choose a leaf album below the library root")
        try:
            validate_manifest(data, root=is_root, album=folder == directory)
        except LBXError as exc:
            raise LBXError(f"{path}: {exc}") from exc
        filters.extend(data.get("filter", []))
        if folder == directory:
            manifest = data
        else:
            tags.update(data.get("tags", []))
            sort = sort or data.get("sort_order")
        if is_root:
            break
    else:
        raise LBXError(f"{directory}: no library root manifest found above this album")

    clean_path(directory.relative_to(folder).as_posix())
    photos = []
    for entry in directory.iterdir():
        if entry.name.startswith("."):
            continue
        if entry.is_symlink():
            raise LBXError(f"{entry}: symlinks are not supported")
        if entry.is_dir():
            raise LBXError(f"{directory}: choose a leaf album without subdirectories")
        if entry.is_file() and entry.suffix.lower() in EXTENSIONS and included_by_filters(entry.name, filters):
            photos.append(clean_path(entry.name))
    return Album(folder, directory, manifest, tags, sort or "taken", sorted(photos))


def library_tags(root):
    """Collect suggestions without requiring unrelated albums to pass preflight."""
    tags = set()
    for folder, dirs, files in os.walk(root):
        dirs[:] = [name for name in dirs if not name.startswith(".")]
        if "manifest.json" not in files:
            continue
        path = Path(folder) / "manifest.json"
        if path.is_symlink():
            continue
        try:
            data = read_json(path)
            validate_manifest(data, root=path.parent == root, album=path.parent != root and not dirs)
        except LBXError as exc:
            print(f"Skipping tag suggestions from {path} ({exc})", file=sys.stderr)
            continue
        tags.update(data.get("tags", []))
        for fields in data.get("media", {}).values():
            tags.update(fields.get("tags", []))
    return tags
