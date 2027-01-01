"""Validate and project a master tree. No server state is needed to scan it."""

import fnmatch
import hashlib
import math
import os
import re
from dataclasses import dataclass
from pathlib import Path

from . import profiles
from .captions import embedded_caption
from .credentials import token_hash
from .images import CACHE_FORMATS, DEFAULT_MAX_SIZE, MAX_SIZE_LIMIT
from .progress import ProgressEvent
from .sorting import SORTS
from .util import LBXError, clean_path, digest, is_digest, read_json, valid_identity, valid_site_id, write_json
from .video_settings import VIDEO_DEFAULTS, video_settings

LANGUAGE = re.compile(r"[A-Za-z]{2,8}(?:-[A-Za-z0-9]{2,8})*")
EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".avi", ".mpg", ".mpeg", ".m4v", ".mts", ".m2ts", ".mkv", ".webm"}
MIN_THUMBNAIL_SIZE = 64
MAX_THUMBNAIL_SIZE = 1600
GRID_DEFAULTS = {
    "thumbnail_shape": "original",
    "thumbnail_size": 320,
    "show_captions": True,
    "show_photo_numbers": True,
}
DEFAULT_SYNC = frozenset({"photos"})
MEDIA_TYPES = frozenset({"photos", "videos"})
DEFAULT_HIDDEN = True
ROOT_FIELDS = {
    "site_id",
    "default_hidden",
    "version",
    "name",
    "author",
    "url",
    "max_size",
    "upload_mode",
    "featured_tags",
    "cache_formats",
}
PHOTO_FIELDS = ("highlight_photo", "title_photo")
ALBUM_FIELDS = {"aliases", "media", *PHOTO_FIELDS}
FIELDS = {
    *ROOT_FIELDS,
    "video",
    "title",
    "description",
    "hidden",
    "sync",
    "visibility",
    "access",
    "tags",
    "sort_order",
    "filter",
    *ALBUM_FIELDS,
    *GRID_DEFAULTS,
}


class LibraryValidationError(LBXError):
    def __init__(self, errors, warnings=(), hints=()):
        self.errors = list(errors)
        self.warnings = list(warnings)
        summary = (
            f"Library validation failed: {len(self.errors)} error{'s' if len(self.errors) != 1 else ''}, "
            f"{len(self.warnings)} warning{'s' if len(self.warnings) != 1 else ''}."
        )
        lines = [summary, "", "Errors (must be fixed):"]
        lines.extend(f"  {index}. {error}" for index, error in enumerate(self.errors, 1))
        if self.warnings:
            lines.extend(("", "Warnings (do not block sync):"))
            lines.extend(f"  - {warning}" for warning in self.warnings)
        if hints:
            lines.append("")
            lines.extend(dict.fromkeys(hints))
        lines.extend(
            (
                "",
                "Sync is blocked until these errors are fixed. No files were uploaded or published.",
                "Any existing server gallery is unchanged. Fix the errors, then rerun lbx doctor.",
            )
        )
        super().__init__("\n".join(lines))


def localized(value, field):
    if isinstance(value, str):
        return
    if (
        isinstance(value, dict)
        and value
        and all(isinstance(k, str) and LANGUAGE.fullmatch(k) and isinstance(v, str) for k, v in value.items())
    ):
        return
    raise LBXError(f"{field} must be text or an object keyed by language")


def string_list(value, field):
    if not isinstance(value, list) or any(not isinstance(v, str) or not v for v in value):
        raise LBXError(f"{field} must be a list of nonempty strings")


def included_by_filters(filename, rules):
    for rule in rules:
        action, pattern = rule.split(":", 1)
        if fnmatch.fnmatchcase(filename, pattern):
            return action == "include"
    return True


def validate_grid(settings):
    if settings.get("thumbnail_shape", "original") not in ("original", "square"):
        raise LBXError("thumbnail_shape must be original or square")
    size = settings.get("thumbnail_size", GRID_DEFAULTS["thumbnail_size"])
    if type(size) is not int or not MIN_THUMBNAIL_SIZE <= size <= MAX_THUMBNAIL_SIZE:
        raise LBXError(f"thumbnail_size must be an integer between {MIN_THUMBNAIL_SIZE} and {MAX_THUMBNAIL_SIZE}")
    for key in ("show_captions", "show_photo_numbers"):
        if key in settings and type(settings[key]) is not bool:
            raise LBXError(f"{key} must be true or false")


def validate_featured_tags(site):
    if "featured_tags" in site:
        tags = site["featured_tags"]
        string_list(tags, "featured_tags")
        if len(set(tags)) != len(tags) or any(not tag.strip() for tag in tags):
            raise LBXError("featured_tags must contain distinct, nonblank tag names")


def validate_site(site):
    if "site_id" in site and not valid_site_id(site["site_id"]):
        raise LBXError("Invalid site_id in root manifest")
    if not isinstance(site.get("name"), str):
        raise LBXError("The root manifest requires a name")
    for key in ("author", "url"):
        if key in site and not isinstance(site[key], str):
            raise LBXError(f"{key} must be text")
    if "default_hidden" in site and type(site["default_hidden"]) is not bool:
        raise LBXError("default_hidden must be true or false")
    video_settings(site)
    validate_image_settings(site)
    validate_featured_tags(site)


def validate_image_settings(site):
    cap = site.get("max_size", 0)
    if type(cap) is not int or not 0 <= cap <= MAX_SIZE_LIMIT:
        raise LBXError(f"max_size must be an integer between 0 and {MAX_SIZE_LIMIT}")
    mode = site.get("upload_mode", "original")
    if mode not in ("original", "display"):
        raise LBXError("upload_mode must be original or display")
    if mode == "display" and not cap:
        raise LBXError(f"Display uploads require a positive max_size, for example {DEFAULT_MAX_SIZE}")
    if "cache_formats" in site:
        formats = site["cache_formats"]
        string_list(formats, "cache_formats")
        if not formats or set(formats) - CACHE_FORMATS.keys() or len(set(formats)) != len(formats):
            raise LBXError('cache_formats must list "jpeg", "webp" or both, without duplicates')


def sync_selection(manifest, parent=DEFAULT_SYNC):
    """A nonempty override replaces the parent selection. An empty one stops traversal."""
    if "sync" not in manifest:
        return parent
    choices = manifest["sync"]
    string_list(choices, "sync")
    selection = frozenset(choices)
    if selection - MEDIA_TYPES or len(selection) != len(choices):
        raise LBXError('sync accepts "photos" and "videos" at most once each')
    return selection if parent else parent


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
    if root:
        validate_site(manifest)
    else:
        video_settings(manifest)
    if album and "title" in manifest and not manifest["title"]:
        raise LBXError("Album title must not be empty")
    for key in ("title", "description"):
        if key in manifest:
            localized(manifest[key], key)
    for key in PHOTO_FIELDS:
        if manifest.get(key) is not None and not isinstance(manifest[key], str):
            raise LBXError(f"{key} must be a filename or null")
    if "hidden" in manifest and type(manifest["hidden"]) is not bool:
        raise LBXError("hidden must be true or false")
    sync_selection(manifest)
    validate_grid(manifest)
    if manifest.get("visibility", "public") not in ("public", "private"):
        raise LBXError("visibility must be public or private")
    if "sort_order" in manifest and (
        not isinstance(manifest["sort_order"], str) or manifest["sort_order"] not in SORTS
    ):
        raise LBXError(f"sort_order must be one of {', '.join(sorted(SORTS))}")
    for key in ("access", "tags", "filter", "aliases"):
        if key in manifest:
            string_list(manifest[key], key)
    if manifest.get("visibility") == "private" and not manifest.get("access"):
        raise LBXError("A private node requires at least one access key")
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
        if "poster_time" in fields:
            seconds = fields["poster_time"]
            if (
                Path(filename).suffix.lower() not in VIDEO_EXTENSIONS
                or type(seconds) not in (int, float)
                or not 0 <= seconds < math.inf
            ):
                raise LBXError(f"{filename}.poster_time must be a nonnegative number of seconds for a video")
        if set(fields) - {"title", "caption", "tags", "poster_time"}:
            raise LBXError(f"Unknown media fields for {filename}")
        for key in ("title", "caption"):
            if key in fields:
                localized(fields[key], f"{filename}.{key}")
        if "tags" in fields:
            string_list(fields["tags"], "tags")


@dataclass
class MediaTotals:
    """Selected master files, counting each directory entry before deduplication."""

    photos: int = 0
    photo_bytes: int = 0
    videos: int = 0
    video_bytes: int = 0

    @property
    def files(self):
        return self.photos + self.videos

    @property
    def size(self):
        return self.photo_bytes + self.video_bytes


@dataclass
class Inventory:
    root: Path
    identity: dict
    site: dict
    nodes: list[dict]
    albums: list[tuple[dict, list[tuple[Path, os.stat_result]], dict]]
    warnings: list[str]
    manifests: dict[str, dict]
    videos: list[tuple[Path, os.stat_result]]
    totals: MediaTotals

    def media(self):
        for _, files, _ in self.albums:
            yield from files

    def photos(self):
        for path, stat in self.media():
            if path.suffix.lower() in EXTENSIONS:
                yield path, stat

    @property
    def cache_path(self):
        return profiles.cache_path(self.root)

    def cached_photos(self):
        """Return reusable entries only. The cache is disposable and may predate captions."""
        if not self.cache_path.exists():
            return {}
        try:
            cache = read_json(self.cache_path)
        except LBXError:
            return {}
        if not isinstance(cache, dict):
            return {}
        valid = {}
        for photo, stat in self.media():
            entry = cache.get(photo.relative_to(self.root).as_posix())
            if not isinstance(entry, dict) or entry.get("stamp") != stamp(stat):
                continue
            if not is_digest(entry.get("hash")):
                continue
            if entry.get("embedded_caption") is not None and not isinstance(entry["embedded_caption"], str):
                continue
            valid[photo] = entry
        return valid


def stamp(stat):
    return [stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns]


def local_hidden(manifest, site, *, album):
    default = site.get("default_hidden", DEFAULT_HIDDEN) if album else False
    return manifest.get("hidden", default)


def effective_access(manifest, parent, site, *, album):
    """Resolve the same inherited rules for inventory and proposed edits."""
    enabled = not local_hidden(manifest, site, album=album) and (parent is None or parent["enabled"])
    acl = list(parent["acl"]) if parent else []
    if manifest.get("visibility") == "private":
        acl.append(sorted(set(manifest["access"])))
    return {"enabled": enabled, "acl": acl}


def inventory(root, credentials, *, progress=None, include_videos=False):
    """Collect enabled media. Planning can also inspect videos before opting in."""
    root = Path(root).resolve()
    if not valid_identity(credentials):
        raise LBXError("Invalid private library profile")
    identity = {key: credentials[key] for key in ("site_id", "secret")}
    nodes, warnings = [], []
    errors, hints, albums, videos = [], [], [], []
    site_manifest = {}
    default_video = VIDEO_DEFAULTS
    inactive_movies = []
    manifests = {}
    totals = MediaTotals()
    found_directories = 0
    aliases = {}
    keys = credentials.get("access", {})
    for label, value in keys.items():
        if not isinstance(value.get("token"), str) or len(value["token"]) < 24:
            raise LBXError(f"Invalid access token for {label}")

    def report(*, finished=False):
        if progress is not None:
            progress(
                ProgressEvent(
                    "Inventory",
                    totals.files,
                    totals.files if finished else None,
                    totals.size,
                    totals.size if finished else None,
                    detail=f"{found_directories:,} directories"
                    if found_directories
                    else "finding directories and file sizes",
                    finished=finished,
                )
            )

    report()

    def walk(directory, parent=None):
        nonlocal site_manifest, default_video, found_directories
        found_directories += 1
        report()
        relative = directory.relative_to(root).as_posix()
        relative = "" if relative == "." else relative
        try:
            clean_path(relative, empty=True)
        except LBXError as exc:
            errors.append(f"{directory}: {exc}")
        try:
            entries = sorted(directory.iterdir())
        except OSError as exc:
            errors.append(f"{directory}: cannot read directory: {exc}")
            return
        entries = [p for p in entries if not p.name.startswith(".")]
        links = {p for p in entries if p.is_symlink()}
        errors.extend(f"{link}: symlinks are not supported" for link in sorted(links))
        entries = [p for p in entries if p not in links]
        directories = [p for p in entries if p.is_dir()]
        files = [p for p in entries if p.is_file() and p.name not in ("manifest.json", "readme.md")]
        album = bool(relative) and not directories
        manifest_path = directory / "manifest.json"
        manifest = {}
        if not relative and manifest_path not in links and not manifest_path.is_file():
            errors.append(f"{manifest_path} is required")
        elif manifest_path not in links and manifest_path.exists():
            try:
                manifest = read_json(manifest_path)
            except LBXError as exc:
                errors.append(str(exc))
            else:
                try:
                    validate_manifest(manifest, root=not relative, album=album)
                except LBXError as exc:
                    errors.append(f"{manifest_path}: {exc}")
                    manifest = {}
        manifests[relative] = manifest
        if not relative:
            site_manifest = manifest
            default_video = video_settings(manifest)
            if manifest.get("site_id") != identity["site_id"]:
                errors.append(f"{manifest_path}: site_id does not match the private profile")
        selection = sync_selection(manifest, parent["selection"] if parent else DEFAULT_SYNC)
        photos = {p for p in files if p.suffix.lower() in EXTENSIONS and "photos" in selection}
        if directories and photos:
            errors.append(
                f"{directory}: contains both photos ({len(photos)}) and subdirectories "
                f"({len(directories)}); photos belong only in leaf album directories."
            )
        elif not relative and photos:
            errors.append(
                f"{directory}: the library root contains photos ({len(photos)}); "
                "photos belong only in leaf album directories below the root."
            )
        if photos and (directories or not relative):
            hints.append(
                "LBX folders hold subdirectories; albums hold photos. Move loose photos into "
                "an album subdirectory, or move nested albums out alongside the photo album. "
                "Both arrangements preserve the clean hierarchy."
            )
        unknown_labels = set(manifest.get("access", [])) - keys.keys()
        if unknown_labels:
            errors.append(f"{manifest_path}: unknown access keys: {', '.join(sorted(unknown_labels))}")
        filters = manifest.get("filter", []) + (parent["filters"] if parent else [])
        tags = sorted(set(manifest.get("tags", [])) | set(parent["tags"] if parent else []))
        description = manifest.get("description", "")
        readme = directory / "readme.md"
        if selection and readme not in links and readme.is_file() and not description:
            try:
                if readme.stat().st_size > 1024 * 1024:
                    raise LBXError(f"{readme} exceeds 1 MiB")
                description = readme.read_text(encoding="utf-8")
            except (OSError, UnicodeError, LBXError) as exc:
                errors.append(f"{readme}: cannot read description: {exc}")
        parent_grid = parent["grid"] if parent else GRID_DEFAULTS
        node = {
            "path": relative,
            "parent": parent["path"] if parent else None,
            "kind": "album" if album else "folder",
            "title": manifest.get("title", manifest.get("name", directory.name)),
            "description": description,
            "tags": tags,
            **effective_access(manifest, parent, site_manifest, album=album),
            "sort_order": manifest.get("sort_order", parent["sort_order"] if parent else "taken"),
            "grid": {key: manifest.get(key, default) for key, default in parent_grid.items()},
            "aliases": manifest.get("aliases", []),
            **{key: manifest.get(key) for key in PHOTO_FIELDS},
            "manifest_hash": digest(manifest),
        }
        video = video_settings(manifest, parent["video"]) if parent else default_video
        nodes.append(node)
        if not selection:
            if relative:
                node.update(excluded=True, enabled=False, aliases=[])
            return
        if album and selection != DEFAULT_SYNC:
            node["sync"] = sorted(selection)
            if video != default_video:
                node["video"] = video
        inherited = dict(node, filters=filters, video=video, selection=selection)
        for alias in node["aliases"]:
            if alias in aliases:
                errors.append(
                    f"{manifest_path}: Duplicate alias {alias!r}; also declared in "
                    f"{root / aliases[alias] / 'manifest.json'}"
                )
            else:
                aliases[alias] = relative
        included, selected, inactive = set(), [], set()
        for path in files:
            movie = path.suffix.lower() in VIDEO_EXTENSIONS
            if movie and "videos" in selection and not album:
                errors.append(f"{path}: videos belong only in leaf album directories below the root")
                continue
            if path.suffix.lower() in EXTENSIONS and "photos" not in selection:
                if included_by_filters(path.name, filters):
                    inactive.add(path.name)
                continue
            if movie and album and "videos" not in selection:
                if included_by_filters(path.name, filters):
                    inactive.add(path.name)
                    inactive_movies.append(path)
                continue
            if path not in photos and not (movie and album):
                warnings.append(f"Ignored unsupported file: {path}")
                continue
            try:
                clean_path(path.name)
            except LBXError as exc:
                errors.append(f"{path}: {exc}")
                continue
            if not included_by_filters(path.name, filters):
                continue
            try:
                stat = path.stat()
            except OSError as exc:
                errors.append(f"{path}: cannot stat media: {exc}")
                continue
            included.add(path.name)
            selected.append((path, stat))
            if movie:
                videos.append((path, stat))
                totals.videos += 1
                totals.video_bytes += stat.st_size
            else:
                totals.photos += 1
                totals.photo_bytes += stat.st_size
            report()
        for key in PHOTO_FIELDS:
            if node[key] in inactive:
                node[key] = None
            elif node[key] is not None and node[key] not in included:
                errors.append(f"{manifest_path}: {key} must name an included photo or video")
        if set(manifest.get("media", {})) - included - inactive:
            warnings.append(f"{directory}: metadata refers to absent or filtered photos or videos")
        if album:
            albums.append((node, selected, manifest.get("media", {})))
        # Continue into mixed directories and past invalid manifests to find
        # independent problems. Nothing discovered here is published on errors.
        for child in directories:
            walk(child, inherited)

    walk(root)
    # Without an opt-in anywhere, --video is an exploratory inventory.
    # Once configured, both planning and sync skip excluded clips.
    if not any("sync" in manifest for manifest in manifests.values()):
        for path in inactive_movies:
            if include_videos:
                try:
                    clean_path(path.name)
                    videos.append((path, path.stat()))
                except (OSError, LBXError) as exc:
                    errors.append(f"{path}: {exc}")
            else:
                warnings.append(f"Ignored unsupported file: {path}")
    paths = {n["path"] for n in nodes}
    for alias in sorted(aliases.keys() & paths):
        warnings.append(f"Alias {alias!r} is shadowed by a real path")
    report(finished=True)
    if errors:
        raise LibraryValidationError(errors, warnings, hints)
    site = {
        key: site_manifest.get(key, default)
        for key, default in (("name", "LBX"), ("author", ""), ("url", ""), ("max_size", 0))
    }
    if any("videos" in node.get("sync", ()) for node in nodes):
        site["video"] = default_video
    if site_manifest.get("upload_mode") == "display":
        site["upload_mode"] = "display"
    for key in ("featured_tags", "cache_formats"):
        if key in site_manifest:
            site[key] = site_manifest[key]
    return Inventory(root, identity, site, nodes, albums, warnings, manifests, videos, totals)


def hash_source(photo, expected_stamp, *, read_caption=False):
    with photo.open("rb") as stream:
        entry = {"stamp": expected_stamp, "hash": hashlib.file_digest(stream, "sha256").hexdigest()}
        if read_caption:
            stream.seek(0)
            entry["embedded_caption"] = embedded_caption(stream)
    if stamp(photo.stat()) != expected_stamp:
        raise LBXError("file changed while scanning; retry the command")
    return entry


def scan(root, credentials, *, rehash=False, cache=True, progress=None):
    tree = inventory(root, credentials, progress=progress)
    return scan_inventory(tree, credentials, rehash=rehash, cache=cache, progress=progress)


def scan_inventory(tree, credentials, *, rehash=False, cache=True, progress=None):
    """Build a sync snapshot from an already validated inventory."""
    root, albums, warnings = tree.root, tree.albums, tree.warnings
    keys = credentials.get("access", {})
    new_cache, media, files, errors = {}, [], {}, []

    def report(event):
        if progress is not None:
            progress(event)

    # Hashing can be expensive for a large archive. Complete the full metadata
    # and hierarchy preflight first, then inspect source bytes only if it passed.
    cached_paths = {} if rehash else tree.cached_photos()
    video_paths = {path for path, _ in tree.videos}
    missing_captions = []
    hash_total = hash_bytes = 0
    for _, photos, fields_by_name in albums:
        for photo, stat in photos:
            if previous := cached_paths.get(photo):
                if (
                    photo not in video_paths
                    and "embedded_caption" not in previous
                    and "caption" not in fields_by_name.get(photo.name, {})
                ):
                    missing_captions.append(photo)
            else:
                hash_total += 1
                hash_bytes += stat.st_size

    # Older caches and files that previously had an override only need a
    # metadata read. The usual stamp check below still guards hash reuse.
    for index, photo in enumerate(missing_captions):
        report(ProgressEvent("Captions", index, len(missing_captions), detail=photo.name))
        try:
            if stamp(photo.stat()) != cached_paths[photo]["stamp"]:
                raise LBXError("file changed after inventory; retry sync")
            with photo.open("rb") as stream:
                cached_paths[photo]["embedded_caption"] = embedded_caption(stream)
        except (OSError, LBXError) as exc:
            errors.append(f"{photo}: cannot read media: {exc}")
    if missing_captions:
        if errors:
            raise LibraryValidationError(errors, warnings)
        report(ProgressEvent("Captions", len(missing_captions), len(missing_captions), finished=True))

    hashed_files = hashed_bytes = 0
    report(
        ProgressEvent("Hashing", total=hash_total, bytes_total=hash_bytes, detail=f"{len(cached_paths):,} cached files")
    )
    for node, photos, fields_by_name in albums:
        for photo, stat in photos:
            source_path = photo.relative_to(root).as_posix()
            fields = fields_by_name.get(photo.name, {})
            try:
                expected_stamp = stamp(stat)
                if stamp(photo.stat()) != expected_stamp:
                    raise LBXError("file changed after inventory; retry sync")
                if photo in cached_paths:
                    entry = cached_paths[photo]
                else:
                    report(
                        ProgressEvent("Hashing", hashed_files, hash_total, hashed_bytes, hash_bytes, detail=photo.name)
                    )
                    entry = hash_source(
                        photo, expected_stamp, read_caption=photo not in video_paths and "caption" not in fields
                    )
                    hashed_files += 1
                    hashed_bytes += stat.st_size
                if photo in video_paths:
                    from .video import scan_clip

                    details = scan_clip(photo, stat, fields, entry)
            except (OSError, LBXError) as exc:
                errors.append(f"{photo}: cannot read media: {exc}")
                continue
            new_cache[source_path] = entry
            source_hash = entry["hash"]
            media.append(
                {
                    "album": node["path"],
                    "filename": photo.name,
                    "source_hash": source_hash,
                    "mtime": stat.st_mtime,
                    "title": fields.get("title", photo.stem),
                    "caption": fields.get("caption", entry.get("embedded_caption") or photo.stem),
                    "tags": sorted(set(node["tags"]) | set(fields.get("tags", []))),
                }
            )
            if photo in video_paths:
                media[-1]["video"] = details
            files[source_hash] = photo
    if errors:
        raise LibraryValidationError(errors, warnings)
    report(
        ProgressEvent(
            "Hashing",
            hashed_files,
            hash_total,
            hashed_bytes,
            hash_bytes,
            detail=f"{len(cached_paths):,} cached files",
            finished=True,
        )
    )
    snapshot = {
        "identity": tree.identity,
        "site": tree.site,
        "nodes": [node for node in tree.nodes if not node.get("excluded")],
        "media": media,
        "access": [
            {"label": label, "token_hash": token_hash(value["token"]), "expires_at": value.get("expires_at")}
            for label, value in sorted(keys.items())
        ],
    }
    if cache:
        # The photo volume may have been unplugged or swapped during hashing.
        profiles.for_root(tree.root, tree.identity["site_id"])
        write_json(tree.cache_path, new_cache, private=True)
    return snapshot, files, warnings
