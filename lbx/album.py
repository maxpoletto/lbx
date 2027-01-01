"""Local library and album editing. Only manifests and directory entries are needed."""

import json
import os
import shlex
import sys
import textwrap
from dataclasses import dataclass
from pathlib import Path

from prompt_toolkit import prompt
from prompt_toolkit.completion import WordCompleter

from . import profiles
from .credentials import active, owner_command
from .grants import report_changes, set_local_group
from .images import CACHE_FORMATS, DEFAULT_MAX_SIZE, MAX_SIZE_LIMIT, cache_formats
from .library import (
    DEFAULT_HIDDEN,
    DEFAULT_SYNC,
    EXTENSIONS,
    GRID_DEFAULTS,
    MAX_THUMBNAIL_SIZE,
    MEDIA_TYPES,
    MIN_THUMBNAIL_SIZE,
    VIDEO_EXTENSIONS,
    included_by_filters,
    inventory,
    local_hidden,
    sync_selection,
    validate_manifest,
)
from .sorting import SORTS
from .util import LBXError, clean_path, read_json, write_json
from .video_settings import VIDEO_DEFAULTS, video_settings


@dataclass
class Album:
    root: Path
    directory: Path
    manifest: dict
    inherited_tags: set[str]
    inherited_sort: str
    stills: list[str]
    movies: list[str]
    inherited_video: dict
    inherited_sync: frozenset[str] = DEFAULT_SYNC
    collection: bool = False
    hidden_by: Path | None = None
    inherited_access: tuple[tuple[str, ...], ...] = ()
    default_hidden: bool = False

    def artwork_choices(self, data):
        selected = sync_selection(data, self.inherited_sync)
        return sorted((self.stills if "photos" in selected else []) + (self.movies if "videos" in selected else []))

    @property
    def photos(self):
        return self.artwork_choices(self.manifest)


def load_album(directory, *, allow_collection=False):
    directory = Path(os.path.abspath(directory))
    if not directory.is_dir():
        raise LBXError(f"{directory}: expected a library root or an existing album directory")

    # Walk up from the album so the closest filter and sort settings win.
    filters, tags, sort = [], set(), None
    hidden_by, access = None, []
    ancestors = []
    for folder in (directory, *directory.parents):
        path = folder / "manifest.json"
        if folder.is_symlink() or path.is_symlink():
            raise LBXError(f"{folder}: symlinks are not supported")
        data = read_json(path) if path.exists() else {}
        is_root = isinstance(data, dict) and "version" in data
        try:
            validate_manifest(data, root=is_root, album=folder == directory and not is_root)
        except LBXError as exc:
            raise LBXError(f"{path}: {exc}") from exc
        if is_root and folder == directory:
            return Album(folder, directory, data, set(), "taken", [], [], VIDEO_DEFAULTS)
        filters.extend(data.get("filter", []))
        if folder == directory:
            manifest = data
        else:
            ancestors.append(data)
            tags.update(data.get("tags", []))
            sort = sort or data.get("sort_order")
            if data.get("hidden", False):
                hidden_by = path
            if data.get("visibility") == "private":
                access.append(tuple(data["access"]))
        if is_root:
            break
    else:
        raise LBXError(f"{directory}: no library root manifest found above this album")

    clean_path(directory.relative_to(folder).as_posix())
    inherited_video = VIDEO_DEFAULTS
    inherited_sync = DEFAULT_SYNC
    for ancestor in reversed(ancestors):
        inherited_video = video_settings(ancestor, inherited_video)
        inherited_sync = sync_selection(ancestor, inherited_sync)
    stills, movies = [], []
    collection = False
    for entry in directory.iterdir():
        if entry.name.startswith("."):
            continue
        if entry.is_symlink():
            raise LBXError(f"{entry}: symlinks are not supported")
        if entry.is_dir():
            if not allow_collection:
                raise LBXError(f"{directory}: expected a leaf album")
            collection = True
        elif entry.is_file() and included_by_filters(entry.name, filters):
            if entry.suffix.lower() in EXTENSIONS:
                stills.append(clean_path(entry.name))
            elif entry.suffix.lower() in VIDEO_EXTENSIONS:
                movies.append(clean_path(entry.name))
    if collection:
        validate_manifest(manifest, root=False, album=False)
    return Album(
        folder,
        directory,
        manifest,
        tags,
        sort or "taken",
        sorted(stills),
        sorted(movies),
        inherited_video,
        inherited_sync=inherited_sync,
        collection=collection,
        hidden_by=hidden_by,
        inherited_access=tuple(reversed(access)),
        default_hidden=local_hidden({}, data, album=not collection),
    )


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


def ask(label, current="", choices=()):
    if current:
        label += f" [{textwrap.shorten(current, width=64, placeholder='…')}]"
    while True:
        if sys.stdin.isatty() and sys.stdout.isatty():
            completer = WordCompleter(choices, sentence=True, ignore_case=True) if choices else None
            answer = prompt(label + " ", completer=completer, complete_while_typing=False)
        else:
            answer = input(label + " ")
        answer = answer.strip()
        if choices and answer == "?":
            print("  " + "\n  ".join(choices))
            continue
        return answer


def edit_field(data, key, label, fallback="", choices=None):
    current = data.get(key)
    if isinstance(current, dict):
        # Keep translations independent when revisiting a localized manifest.
        translations = current.copy()
        for lang in current:
            edit_field(translations, lang, f"{label} ({lang})")
        if translations:
            data[key] = translations
        else:
            del data[key]
        return
    while True:
        answer = ask(label, current or fallback, choices or ())
        if answer == "-":
            data.pop(key, None)
            return
        selected = answer or current
        if choices is not None and selected and selected not in choices:
            print("Choose a listed value with Tab or type - to reset.")
            continue
        if answer:
            data[key] = answer
        return


def edit_tags(data, inherited, known, key="tags"):
    original = data.get(key, [])
    tags = original.copy()
    if inherited:
        print("Inherited tags  " + ", ".join(sorted(inherited)))
    print("Type a new tag or press Tab to choose one. Use -tag to remove it. Enter finishes.")
    while True:
        available = sorted(known.difference(tags, inherited), key=lambda tag: (tag.casefold(), tag))
        choices = ["+" + tag if tag.startswith(("-", "+", "?")) else tag for tag in available]
        choices.extend("-" + tag for tag in tags)
        answer = ask("Tag" if key == "tags" else "Featured tag", ", ".join(tags) or "none", choices)
        if not answer:
            break
        if answer == "?":
            print("No suggestions yet. Type a new tag to add it.")
        elif answer == "-":
            tags.clear()
        elif answer.startswith("-"):
            tag = answer[1:].strip()
            if tag in tags:
                tags.remove(tag)
            else:
                print("Only local tags can be removed here.")
        else:
            tag = answer.removeprefix("+").strip()
            if tag in inherited or tag in tags:
                print("This tag already applies here.")
            elif tag:
                tags.append(tag)
                known.add(tag)
    if tags != original:
        if tags or key == "featured_tags":
            data[key] = tags
        else:
            data.pop(key, None)


def edit_featured_tags(data, known):
    print("\nChoose tags for the home page and Tags menu. This does not tag any photos.")
    current = "all" if "featured_tags" not in data else "pick" if data["featured_tags"] else "none"
    while True:
        answer = ask("Featured tags (all/pick/none)", current, ["all", "pick", "none"]).lower() or current
        if answer in ("-", "all"):
            data.pop("featured_tags", None)
        elif answer == "none":
            data["featured_tags"] = []
        elif answer == "pick":
            print("Add tags in display order.")
            data.setdefault("featured_tags", [])
            edit_tags(data, set(), known, "featured_tags")
        else:
            print("Choose all, pick or none.")
            continue
        return


def edit_number(data, key, label, default, *, video=False):
    while True:
        answer = ask(label, str(data.get(key, default)))
        if not answer:
            return
        if answer == "-":
            data.pop(key, None)
            return
        try:
            value = int(answer)
            updated = {**data, key: value}
            if video:
                video_settings({"video": updated})
            else:
                validate_manifest(updated, root=True, album=False)
        except LBXError as exc:
            print(exc)
        except ValueError:
            print("Enter a whole number.")
        else:
            data[key] = value
            return


def edit_switch(data, key, label, default, *, invert=False):
    while True:
        current = "yes" if data.get(key, default) != invert else "no"
        answer = ask(label + " (yes/no)", current, ["yes", "no"]).lower()
        if not answer:
            return
        if answer == "-":
            data.pop(key, None)
            return
        if answer in ("y", "yes", "true", "n", "no", "false"):
            data[key] = (answer in ("y", "yes", "true")) != invert
            return
        print("Choose yes or no.")


def edit_visibility(data, key, label, default):
    edit_switch(data, key, label, default, invert=True)


def edit_list(data, key, label, choices=None):
    """Replace a list one entry per line so patterns can contain spaces and commas."""
    original = data.get(key, [])
    values = []
    while True:
        answer = ask("Next entry" if values else label, "" if values else ", ".join(original) or "none", choices or ())
        if answer and answer != "-":
            if choices is not None and answer not in choices:
                print("Choose an active key with Tab or create a key with lbx access.")
                continue
            if key == "filter":
                try:
                    validate_manifest({**data, key: [answer]}, root=True, album=False)
                except LBXError as exc:
                    print(exc)
                    continue
            values.append(answer)
            continue
        if answer == "-":
            values = []
        elif not values and original:
            return
        if key == "access" and data.get("visibility") == "private" and not values:
            if original:
                set_local_group(data, [])
                print("Clearing the last key also hides this directory.")
                return
            print("Private visibility requires at least one access key.")
            continue
        if values != original:
            if values:
                data[key] = values
            else:
                data.pop(key, None)
        return


def edit_site_details(data):
    while True:
        name = ask("Library name (breadcrumbs)", data["name"]) or data["name"]
        if name and name != "-":
            break
        print("A library name is required.")
    # init writes the same name twice. Keep a distinct or translated heading intact.
    if data.get("title") == data["name"]:
        data["title"] = name
    data["name"] = name
    edit_field(data, "title", "Home page heading", name)
    edit_field(data, "author", "Author", "none")
    edit_field(data, "url", "Website URL (informational only)", "none")


def edit_cache_formats(data):
    current = cache_formats(data)
    label = "both" if len(current) == 2 else current[0]
    print("JPEG encodes quickly. Both formats can use more cache space. Uploads are unaffected.")
    while True:
        choice = ask("Viewer cache (jpeg/webp/both)", label, [*CACHE_FORMATS, "both"])
        if not choice:
            return
        if choice == "-":
            data.pop("cache_formats", None)
            return
        if choice == "both" or choice in CACHE_FORMATS:
            data["cache_formats"] = list(CACHE_FORMATS) if choice == "both" else [choice]
            return
        print("Choose jpeg, webp or both. Type - to reset to jpeg.")


SYNC_CHOICES = {"none": frozenset(), "photos": DEFAULT_SYNC, "videos": frozenset({"videos"}), "both": MEDIA_TYPES}


def edit_sync(album, data):
    def label(selection):
        return next(name for name, value in SYNC_CHOICES.items() if value == selection)

    inherited = album.inherited_sync
    if not inherited:
        print("A parent excludes this directory from sync. Edit the parent to include it.")
        return
    current = label(sync_selection(data, inherited)) if "sync" in data else f"inherit ({label(inherited)})"
    print("Choosing none excludes this directory and everything below it from the server.")
    while True:
        answer = ask("Synchronize (inherit/photos/videos/both/none)", current, ["inherit", *SYNC_CHOICES]).lower()
        if not answer:
            return
        if answer in ("-", "inherit"):
            data.pop("sync", None)
            return
        if answer in SYNC_CHOICES:
            data["sync"] = sorted(SYNC_CHOICES[answer])
            return
        print("Choose inherit, photos, videos, both or none.")


def edit_video(data, inherited=VIDEO_DEFAULTS):
    print("\nFFmpeg prepares video on the master. Display uploads an MP4 and a JPEG preview.")
    print("Original also backs up the source file.")
    settings = data.get("video", {}).copy()
    edit_field(
        settings, "upload_mode", "Video uploads (display/original)", inherited["upload_mode"], ["display", "original"]
    )
    for key, label in (("max_resolution", "Maximum resolution (e.g. 1080 for 1080p)"), ("max_fps", "Maximum fps")):
        edit_number(settings, key, label, inherited[key], video=True)
    edit_field(settings, "encoder", "Encoder", inherited["encoder"], ["libx264", "h264_videotoolbox"])
    if settings.get("encoder", inherited["encoder"]) == "h264_videotoolbox":
        print("VideoToolbox targets 5 Mbps on macOS.")
    else:
        edit_number(settings, "quality", "CRF (lower values give higher quality)", inherited["quality"], video=True)
    if settings:
        data["video"] = settings
    else:
        data.pop("video", None)


def edit_library_defaults(data):
    print("\nImage delivery and album layout")
    print("Original uploads keep full files. Display uploads send resized JPEGs and cannot back up your originals.")
    edit_field(data, "upload_mode", "Upload mode (original/display)", "original", ["original", "display"])
    if data.get("upload_mode") == "display":
        print("Previous uploads stay on the server. Changing the limit can require new uploads.")
        if not data.get("max_size"):
            data["max_size"] = DEFAULT_MAX_SIZE
        label = f"Longest edge for uploads and downloads (1–{MAX_SIZE_LIMIT} px, reset to {DEFAULT_MAX_SIZE})"
        edit_number(data, "max_size", label, DEFAULT_MAX_SIZE)
        data.setdefault("max_size", DEFAULT_MAX_SIZE)
    else:
        edit_number(data, "max_size", f"Longest edge including downloads (0–{MAX_SIZE_LIMIT} px, 0 removes the cap)", 0)
    edit_cache_formats(data)
    print("\nAlbum layout")
    label = f"Maximum thumbnail width in pixels ({MIN_THUMBNAIL_SIZE}–{MAX_THUMBNAIL_SIZE})"
    edit_number(data, "thumbnail_size", label, GRID_DEFAULTS["thumbnail_size"])
    edit_field(
        data,
        "thumbnail_shape",
        "Thumbnail shape (original/square)",
        GRID_DEFAULTS["thumbnail_shape"],
        ["original", "square"],
    )
    edit_switch(data, "show_captions", "Show captions under thumbnails?", GRID_DEFAULTS["show_captions"])
    edit_switch(data, "show_photo_numbers", "Show photo numbers?", GRID_DEFAULTS["show_photo_numbers"])

    print("\nPublishing settings apply to the whole library.")
    edit_visibility(data, "default_hidden", "Show albums that have no explicit visibility switch?", DEFAULT_HIDDEN)
    print("The first matching filter wins. To replace the list, enter one rule per line, then a blank line.")
    edit_list(data, "filter", "Filename filter (e.g. exclude:*.tif or include:*)")


def edit_publishing(album, data, library_name):
    target = "library" if album.directory == album.root else "collection" if album.collection else "album"
    print("\nHidden content still syncs. Visitors cannot see it.")
    if album.hidden_by:
        print(f"An ancestor hides this {target} in {album.hidden_by}. Showing it here cannot override that.")
    for group in album.inherited_access:
        print("Inherited private access requires one of  " + ", ".join(group))
    edit_visibility(data, "hidden", f"Show the {target}?", album.default_hidden)
    edit_field(
        data, "visibility", "Local visibility (public/private, reset to public)", "public", ["public", "private"]
    )
    if data.get("visibility") == "private" or data.get("access"):
        choices = None
        if profiles.manifest_id(album.root):
            keys = profiles.for_root(album.root).get("access", {})
            choices = sorted(label for label, key in keys.items() if active(key))
            if not choices and data.get("visibility") == "private" and not data.get("access"):
                command = owner_command("access", album.root, library_name)
                raise LBXError(f"No active keys. Run {command} to create one first.")
        print("Any one of these keys unlocks this level. Enter one per line, then a blank line.")
        print("Use key names from lbx access. Keep secret tokens out of the manifest.")
        edit_list(data, "access", "Key name", choices)
    if not sync_selection(data, album.inherited_sync):
        print("Excluded from sync. Visibility settings are saved for later.")
    elif album.hidden_by or data.get("hidden", album.default_hidden):
        print("After sync this will be hidden.")
    elif album.inherited_access or data.get("visibility") == "private":
        print("After sync this will be private. Each private level requires a matching key.")
    else:
        print(f"After sync this {target} will be public.")


def preview_visibility(album, data):
    if not any(data.get(key) != album.manifest.get(key) for key in ("hidden", "default_hidden")):
        return
    if profiles.manifest_id(album.root):
        try:
            owner = profiles.for_root(album.root)
            tree = inventory(album.root, owner)
            relative = album.directory.relative_to(album.root).as_posix()
            report_changes(tree, {"" if relative == "." else relative: data}, owner.get("access", {}))
            return
        except LBXError as exc:
            print(f"Cannot preview individual albums: {exc}", file=sys.stderr)
    print("Warning: visibility changes can affect all descendants. Check lbx tree before sync.", file=sys.stderr)


def edit_artwork(album, data):
    choices = album.artwork_choices(data)
    if not (choices or data.get("highlight_photo") or data.get("title_photo")):
        return
    for key, label, fallback in (
        ("highlight_photo", "Highlight photo (album card)", "first filename"),
        ("title_photo", "Title photo (wide banner)", "none"),
    ):
        current = data.get(key)
        hidden = (current in album.movies or current in album.stills) and current not in choices
        if hidden:
            print(f"{label} uses {current}. Its artwork is hidden while the file is excluded.")
        edit_field(data, key, label, fallback, [*choices, current] if hidden else choices)


def edit_metadata(album, data, library_name):
    is_root = album.directory == album.root
    if is_root:
        edit_site_details(data)
    else:
        edit_field(data, "title", "Title", album.directory.name)
    description = "readme.md" if (album.directory / "readme.md").is_file() else "none"
    edit_field(data, "description", "Description", description)
    if is_root:
        print("\nTags and sort order apply throughout the library. Albums can override the sort order.")
    known = library_tags(album.root)
    edit_tags(data, album.inherited_tags, known)
    orders = ", ".join(key for key in SORTS if ":" not in key)
    edit_field(data, "sort_order", f"Sort order ({orders}, optional :rev)", album.inherited_sort, sorted(SORTS))
    if is_root:
        edit_featured_tags(data, known)
        edit_library_defaults(data)
    edit_sync(album, data)
    selected = sync_selection(data, album.inherited_sync)
    if "videos" in selected:
        edit_video(data, album.inherited_video)
    if not is_root and not album.collection and selected:
        edit_artwork(album, data)
    edit_publishing(album, data, library_name)


def edit_album(directory, *, library_name=None, video_only=False):
    album = load_album(directory, allow_collection=True)
    path = album.directory / "manifest.json"
    data = album.manifest.copy()
    is_root = album.directory == album.root
    if is_root:
        print(f"Library  {album.root}")
    elif album.collection:
        print(f"Collection  {album.directory.relative_to(album.root)}")
    else:
        print(f"Album  {album.directory.relative_to(album.root)} ({len(album.photos)} included items)")
    print("Enter keeps a setting. Type - to reset it. Ctrl-C cancels without saving.")
    print("Tab completes tags and choices. Type ? to list them.")
    try:
        if video_only:
            if "videos" not in sync_selection(data, album.inherited_sync):
                print("Videos are excluded. Run the full album editor to select them for sync.")
            edit_video(data, album.inherited_video)
        else:
            edit_metadata(album, data, library_name)
        validate_manifest(data, root=is_root, album=not is_root and not album.collection)
        if data == album.manifest:
            print("No changes.")
            return
        print(f"\nChanges to {path}")
        for key in sorted(data.keys() | album.manifest.keys()):
            if data.get(key) != album.manifest.get(key):
                value = json.dumps(data[key], ensure_ascii=False) if key in data else "(reset)"
                print(f"  {key}  {value}")
        if data.get("sync") != album.manifest.get("sync"):
            print("Review removals with sync --prune before publishing. Child manifests stay unchanged.")
        if is_root or album.collection:
            preview_visibility(album, data)
        if ask("Save changes?", "y/N").lower() not in ("y", "yes"):
            print("Cancelled. No changes saved.")
            return
    except (KeyboardInterrupt, EOFError):
        raise LBXError("Cancelled. No changes saved.") from None

    if load_album(album.directory, allow_collection=True) != album:
        raise LBXError("Manifest or album contents changed during editing. No changes saved. Please try again.")
    write_json(path, data, mode=path.stat().st_mode & 0o777 if path.exists() else 0o644)
    print(f"Saved {path}")
    if profiles.manifest_id(album.root):
        print(f"Run {owner_command('sync', album.root, library_name)} to publish.")
    else:
        print(f"Run lbx init {shlex.quote(str(album.root))} before the first sync.")
