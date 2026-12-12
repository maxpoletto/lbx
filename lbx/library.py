"""Validate and project a master tree. No server state is needed to scan it."""

import fnmatch
import hashlib
import re
from pathlib import Path

from .util import LBXError, clean_path, digest, read_json, write_json

EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff"}
SORTS = {"name", "name:rev", "taken", "taken:rev", "mtime", "mtime:rev"}
FIELDS = {"version", "name", "author", "url", "max_size", "title", "description", "enabled",
          "visibility", "access", "tags", "sort_order", "filter", "aliases", "title_photo",
          "highlight_photo", "media"}
ROOT_FIELDS = {"version", "name", "author", "url", "max_size"}
ALBUM_FIELDS = {"aliases", "title_photo", "highlight_photo", "media"}


def localized(value, field):
    if isinstance(value, str):
        return
    if isinstance(value, dict) and value and all(
        isinstance(k, str) and re.fullmatch(r"[A-Za-z]{2,8}(?:-[A-Za-z0-9]{2,8})*", k)
        and isinstance(v, str) for k, v in value.items()
    ):
        return
    raise LBXError(f"{field} must be text or an object keyed by language")


def string_list(value, field):
    if not isinstance(value, list) or any(not isinstance(v, str) or not v for v in value):
        raise LBXError(f"{field} must be a list of nonempty strings")


def validate_manifest(manifest, *, root, album):
    if not isinstance(manifest, dict):
        raise LBXError("Manifest must be a JSON object")
    if unknown := set(manifest) - FIELDS:
        raise LBXError(f"Unknown manifest fields: {', '.join(sorted(unknown))}")
    if not root and ROOT_FIELDS & manifest.keys():
        raise LBXError("Site settings may only appear in the root manifest")
    if not album and ALBUM_FIELDS & manifest.keys():
        raise LBXError("aliases, media, and cover photos belong in album manifests")
    if root and manifest.get("version") != "1":
        raise LBXError('The root manifest must specify "version": "1"')
    if root and not isinstance(manifest.get("name"), str):
        raise LBXError("The root manifest requires a name")
    if album and not manifest.get("title"):
        raise LBXError("Album manifests require a title")
    for key in ("title", "description"):
        if key in manifest:
            localized(manifest[key], key)
    for key in ("name", "author", "url", "title_photo", "highlight_photo"):
        if key in manifest and not isinstance(manifest[key], str):
            raise LBXError(f"{key} must be text")
    if "enabled" in manifest and type(manifest["enabled"]) is not bool:
        raise LBXError("enabled must be true or false")
    if manifest.get("visibility", "public") not in ("public", "private"):
        raise LBXError("visibility must be public or private")
    if "sort_order" in manifest and (not isinstance(manifest["sort_order"], str) or manifest["sort_order"] not in SORTS):
        raise LBXError(f"sort_order must be one of {', '.join(sorted(SORTS))}")
    cap = manifest.get("max_size", 0)
    if type(cap) is not int or not 0 <= cap <= 20000:
        raise LBXError("max_size must be an integer between 0 and 20000")
    for key in ("access", "tags", "filter", "aliases"):
        if key in manifest:
            string_list(manifest[key], key)
    if manifest.get("visibility") == "private" and not manifest.get("access"):
        raise LBXError("A private node requires at least one access label")
    for rule in manifest.get("filter", []):
        action, sep, pattern = rule.partition(":")
        if action not in ("include", "exclude") or not sep or not pattern:
            raise LBXError(f"Invalid filter rule: {rule}")
    for alias in manifest.get("aliases", []):
        clean_path(alias)
    media = manifest.get("media", {})
    if not isinstance(media, dict):
        raise LBXError("media must be an object keyed by filename")
    for filename, fields in media.items():
        if "/" in clean_path(filename) or not isinstance(fields, dict):
            raise LBXError("Media metadata must be keyed by a filename")
        if set(fields) - {"title", "caption", "tags"}:
            raise LBXError(f"Unknown media fields for {filename}")
        for key in ("title", "caption"):
            if key in fields:
                localized(fields[key], f"{filename}.{key}")
        if "tags" in fields:
            string_list(fields["tags"], "tags")


def scan(root, credentials, *, rehash=False, cache=True):
    root = Path(root).resolve()
    identity = read_json(root / ".lbx/identity.json")
    if (not isinstance(identity, dict) or not isinstance(identity.get("site_id"), str)
            or not re.fullmatch(r"[0-9a-f]{32}", identity["site_id"])
            or not isinstance(identity.get("secret"), str) or not re.fullmatch(r"[0-9a-f]{64}", identity["secret"])):
        raise LBXError("Invalid .lbx/identity.json; restore the original collection identity")
    cache_path = root / ".lbx/hash-cache.json"
    old_cache = read_json(cache_path) if cache_path.exists() else {}
    new_cache, nodes, media, files, warnings = {}, [], [], {}, []
    aliases = {}
    keys = credentials.get("access", {})
    for label, value in keys.items():
        if not isinstance(value.get("token"), str) or len(value["token"]) < 24:
            raise LBXError(f"Invalid access token for {label}")

    def walk(directory, parent=None):
        relative = directory.relative_to(root).as_posix()
        relative = "" if relative == "." else clean_path(relative)
        entries = sorted(directory.iterdir())
        entries = [p for p in entries if not p.name.startswith(".")]
        if any(p.is_symlink() for p in entries):
            raise LBXError(f"{directory}: symlinks are not supported")
        directories = [p for p in entries if p.is_dir()]
        photos = [p for p in entries if p.is_file() and p.suffix.lower() in EXTENSIONS]
        if directories and photos or not relative and photos:
            raise LBXError(f"{directory}: put photos in leaf album directories")
        album = bool(relative) and not directories
        manifest_path = directory / "manifest.json"
        if not manifest_path.is_file() and (album or not relative):
            raise LBXError(f"{manifest_path} is required")
        manifest = read_json(manifest_path) if manifest_path.exists() else {}
        try:
            validate_manifest(manifest, root=not relative, album=album)
        except LBXError as exc:
            raise LBXError(f"{manifest_path}: {exc}") from exc
        unknown_labels = set(manifest.get("access", [])) - keys.keys()
        if unknown_labels:
            raise LBXError(f"{manifest_path}: unknown access labels: {', '.join(sorted(unknown_labels))}")
        filters = manifest.get("filter", []) + (parent["filters"] if parent else ["include:*"])
        tags = sorted(set(manifest.get("tags", [])) | set(parent["tags"] if parent else []))
        acl = list(parent["acl"]) if parent else []
        if manifest.get("visibility") == "private":
            acl.append(sorted(set(manifest["access"])))
        description = manifest.get("description", "")
        readme = directory / "readme.md"
        if readme.is_file() and not description:
            if readme.stat().st_size > 1024 * 1024:
                raise LBXError(f"{readme} exceeds 1 MiB")
            description = readme.read_text(encoding="utf-8")
        node = {
            "path": relative, "parent": parent["path"] if parent else None,
            "kind": "album" if album else "folder",
            "title": manifest.get("title", manifest.get("name", directory.name.replace("-", " ").title())),
            "description": description, "tags": tags, "acl": acl,
            "enabled": manifest.get("enabled", True) and (parent["enabled"] if parent else True),
            "sort_order": manifest.get("sort_order", parent["sort_order"] if parent else "taken"),
            "aliases": manifest.get("aliases", []),
            "title_photo": manifest.get("title_photo", manifest.get("highlight_photo")),
            "manifest_hash": digest(manifest),
        }
        nodes.append(node)
        inherited = dict(node, filters=filters)
        for alias in node["aliases"]:
            if alias in aliases:
                raise LBXError(f"Duplicate alias {alias!r} in {relative} and {aliases[alias]}")
            aliases[alias] = relative
        included = set()
        for photo in photos:
            clean_path(photo.name)
            include = False
            for rule in filters:
                action, pattern = rule.split(":", 1)
                if fnmatch.fnmatchcase(photo.name, pattern):
                    include = action == "include"
                    break
            if not include:
                continue
            included.add(photo.name)
            source_path = photo.relative_to(root).as_posix()
            stat = photo.stat()
            stamp = [stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns]
            previous = old_cache.get(source_path, {})
            if not rehash and previous.get("stamp") == stamp:
                source_hash = previous["hash"]
            else:
                with photo.open("rb") as stream:
                    source_hash = hashlib.file_digest(stream, "sha256").hexdigest()
                after = photo.stat()
                if stamp != [after.st_size, after.st_mtime_ns, after.st_ctime_ns]:
                    raise LBXError(f"{photo} changed while scanning; retry sync")
            new_cache[source_path] = {"stamp": stamp, "hash": source_hash}
            fields = manifest.get("media", {}).get(photo.name, {})
            media.append({
                "album": relative, "filename": photo.name, "source_hash": source_hash,
                "mtime": stat.st_mtime, "title": fields.get("title", photo.stem.replace("_", " ")),
                "caption": fields.get("caption", ""),
                "tags": sorted(set(tags) | set(fields.get("tags", []))),
            })
            files[source_hash] = photo
        if node["title_photo"] and node["title_photo"] not in included:
            raise LBXError(f"{manifest_path}: title_photo must name an included photo")
        if set(manifest.get("media", {})) - included:
            warnings.append(f"{relative}: metadata refers to absent or filtered photos")
        for entry in entries:
            if entry.is_file() and entry not in photos and entry.name not in ("manifest.json", "readme.md"):
                warnings.append(f"Ignored unsupported file: {entry.relative_to(root)}")
        for child in directories:
            walk(child, inherited)

    walk(root)
    paths = {n["path"] for n in nodes}
    for alias in aliases.keys() & paths:
        warnings.append(f"Alias {alias!r} is shadowed by a real path")
    root_manifest = read_json(root / "manifest.json")
    snapshot = {
        "identity": identity,
        "site": {key: root_manifest.get(key, default) for key, default in
                 (("name", "LBX"), ("author", ""), ("url", ""), ("max_size", 0))},
        "nodes": nodes, "media": media,
        "access": [{"label": label, "token_hash": hashlib.sha256(value["token"].encode()).hexdigest(),
                    "expires_at": value.get("expires_at")} for label, value in sorted(keys.items())],
    }
    if cache:
        write_json(cache_path, new_cache)
    return snapshot, files, warnings
