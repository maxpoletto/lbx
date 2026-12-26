"""One-time conversion of legacy visibility flags and video opt-ins."""

import argparse
import os
from pathlib import Path

from lbx.library import validate_manifest
from lbx.util import LBXError, read_json, write_json


def convert(manifest):
    if not isinstance(manifest, dict):
        raise LBXError("Manifest must be a JSON object")
    result = manifest.copy()
    for old, new in (("enabled", "hidden"), ("default_enabled", "default_hidden")):
        if old in result:
            if new in result or type(result[old]) is not bool:
                raise LBXError(f"Expected a boolean {old} and no {new}")
            result[new] = not result.pop(old)
    video = result.get("video")
    if isinstance(video, dict) and "sync" not in result:
        if video.get("upload_mode") == "disabled":
            result["sync"] = ["photos"]
            # Formerly a child opting back in below this node started in display mode.
            result["video"] = video | {"upload_mode": "display"}
        else:
            result["sync"] = ["photos", "videos"]
    return result


def fail(error):
    raise error


def migrate(root, *, apply=False):
    root = root.resolve(strict=True)
    changes = []
    for directory, dirs, _files in os.walk(root, onerror=fail):
        folder = Path(directory)
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        path = folder / "manifest.json"
        if path.is_symlink() or any((folder / d).is_symlink() for d in dirs):
            raise LBXError(f"{folder}: Refusing to migrate through a symbolic link")
        if folder != root and not path.exists():
            continue
        before = read_json(path)
        try:
            after = convert(before)
            validate_manifest(after, root=folder == root, album=folder != root and not dirs)
        except LBXError as exc:
            raise LBXError(f"{path}: {exc}") from exc
        if before != after:
            fields = [
                f"{key}={after[key]}"
                for key in ("hidden", "default_hidden", "sync")
                if key in after and key not in before
            ]
            print(path.relative_to(root), *fields)
            changes.append((path, before, after))
    if apply:
        for path, before, after in changes:
            if path.is_symlink() or path.resolve() != path or read_json(path) != before:
                raise LBXError(f"{path}: Changed during migration, rerun the preview")
            write_json(path, after, mode=path.stat().st_mode & 0o777)
    return len(changes)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="Master library directory")
    parser.add_argument("--apply", action="store_true", help="Rewrite the affected manifests")
    args = parser.parse_args()
    try:
        count = migrate(args.root, apply=args.apply)
    except (LBXError, OSError) as exc:
        parser.exit(1, f"{exc}\n")
    print(f"Updated {count} manifests." if args.apply else f"Preview of {count} manifests. Use --apply to write.")
