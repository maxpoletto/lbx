"""Check a client's projected library before planning or publishing it."""

import math
from pathlib import Path

from .library import (
    PHOTO_FIELDS,
    VIDEO_EXTENSIONS,
    localized,
    string_list,
    sync_selection,
    validate_grid,
    validate_site,
)
from .sorting import SORTS
from .util import LBXError, clean_path, is_digest, valid_identity
from .video_settings import album_videos


def finite_number(value):
    # SQLite binds JSON integers as signed 64-bit values before applying REAL affinity.
    if type(value) is int:
        return -(2**63) <= value < 2**63
    return isinstance(value, float) and math.isfinite(value)


def validate_keys(keys):
    labels, hashes = set(), set()
    for key in keys:
        label, token_hash = key["label"], key["token_hash"]
        if not isinstance(label, str) or not label or not is_digest(token_hash):
            raise LBXError("Invalid access key")
        if label in labels or token_hash in hashes:
            raise LBXError("Duplicate access label or key")
        if key.get("expires_at") is not None and not finite_number(key["expires_at"]):
            raise LBXError("Invalid key expiry")
        labels.add(label)
        hashes.add(token_hash)
    return labels


def validate_hierarchy(paths):
    for path, node in paths.items():
        if not path:
            if node["parent"] is not None:
                raise LBXError("Root may not have a parent")
            continue
        parent_path = path.rpartition("/")[0]
        parent = paths.get(parent_path)
        if node["parent"] != parent_path or not parent or parent["kind"] != "folder":
            raise LBXError(f"{path}: invalid parent folder")
        if node["enabled"] and not parent["enabled"]:
            raise LBXError(f"{path}: cannot enable a child of a disabled folder")
        # Each parent group must still require one of its keys. A child may
        # accept fewer alternatives or impose additional requirements.
        groups = [set(group) for group in node["acl"]]
        for required in parent["acl"]:
            if not any(group.issubset(required) for group in groups):
                raise LBXError(f"{path}: missing inherited access requirement")


def validate_nodes(nodes, labels):
    paths = {node["path"]: node for node in nodes}
    if len(paths) != len(nodes) or "" not in paths or paths[""]["kind"] != "folder":
        raise LBXError("Snapshot requires unique paths and a root folder")
    aliases = set()
    for path, node in paths.items():
        clean_path(path, empty=True)
        if node["kind"] not in ("album", "folder") or node["sort_order"] not in SORTS:
            raise LBXError("Invalid node type or sort order")
        if not is_digest(node["manifest_hash"]):
            raise LBXError("Invalid manifest hash")
        selection = sync_selection(node)
        if not selection or ("sync" in node and node["kind"] != "album"):
            raise LBXError("Invalid sync selection in snapshot")
        if "video" in node and "videos" not in selection:
            raise LBXError("Video settings require an album that syncs videos")
        validate_grid(node.get("grid", {}))
        localized(node["title"], "title")
        localized(node["description"], "description")
        string_list(node["tags"], "tags")
        if type(node["enabled"]) is not bool or not isinstance(node["acl"], list):
            raise LBXError("Invalid enabled flag or ACL")
        for group in node["acl"]:
            if not isinstance(group, list) or not group or set(group) - labels:
                raise LBXError("Unknown or empty access group")
        string_list(node["aliases"], "aliases")
        for alias in node["aliases"]:
            clean_path(alias)
            if alias in aliases or node["kind"] != "album":
                raise LBXError("Duplicate alias or folder alias")
            aliases.add(alias)
    validate_hierarchy(paths)
    return paths


def validate_clip(details, filename, settings):
    if not settings or Path(filename).suffix.lower() not in VIDEO_EXTENSIONS:
        raise LBXError("Video requires an enabled video configuration and a supported filename")
    if not isinstance(details, dict):
        raise LBXError("Invalid video metadata")
    seconds, poster_time = details["seconds"], details["poster_time"]
    if not finite_number(seconds) or not finite_number(poster_time) or not 0 <= poster_time < seconds:
        raise LBXError("Invalid video duration or poster_time")
    if details.get("taken") is not None and not isinstance(details["taken"], str):
        raise LBXError("Invalid video date")


def validate_media(media, paths, settings):
    seen = set()
    for item in media:
        album, filename = item["album"], item["filename"]
        if paths[album]["kind"] != "album" or "/" in clean_path(filename):
            raise LBXError("Invalid media path")
        if not is_digest(item["source_hash"]):
            raise LBXError("Invalid source hash")
        if "video" in item:
            validate_clip(item["video"], filename, settings.get(album))
        elif "photos" not in paths[album].get("sync", ["photos"]):
            raise LBXError("Photo excluded by album sync selection")
        if not finite_number(item["mtime"]):
            raise LBXError("Invalid modification time")
        if (album, filename) in seen:
            raise LBXError("Duplicate filename within an album")
        seen.add((album, filename))
        localized(item["title"], "title")
        localized(item["caption"], "caption")
        string_list(item["tags"], "tags")
    for path, node in paths.items():
        for field in PHOTO_FIELDS:
            filename = node.get(field)
            if filename is not None and (not isinstance(filename, str) or (path, filename) not in seen):
                raise LBXError(f"{path}: {field} must name an included photo or video in this album")


def validate_snapshot(snapshot):
    """Validate incoming metadata and return the enabled albums' video settings."""
    try:
        if not valid_identity(snapshot["identity"]):
            raise LBXError("Invalid collection identity")
        for field in ("access", "nodes", "media"):
            if not isinstance(snapshot[field], list):
                raise LBXError(f"{field} must be a list")
        if "max_size" not in snapshot["site"]:
            raise LBXError("Missing max_size")
        validate_site(snapshot["site"])
        labels = validate_keys(snapshot["access"])
        paths = validate_nodes(snapshot["nodes"], labels)
        if "video" not in snapshot["site"] and any("videos" in node.get("sync", ()) for node in snapshot["nodes"]):
            raise LBXError("Album video overrides require a site video default")
        settings = album_videos(snapshot["site"], snapshot["nodes"])
        validate_media(snapshot["media"], paths, settings)
        return settings
    except (KeyError, TypeError, AttributeError) as exc:
        raise LBXError("Malformed snapshot") from exc
