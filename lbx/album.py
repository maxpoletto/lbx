"""Local album metadata editing. Only manifests and directory entries are needed."""

import json
import os
import shlex
import sys
import textwrap
from dataclasses import dataclass
from pathlib import Path

from prompt_toolkit import prompt
from prompt_toolkit.completion import WordCompleter

from .library import EXTENSIONS, SORTS, included_by_filters, validate_manifest
from .util import LBXError, clean_path, read_json, write_json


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


def edit_tags(data, inherited, known):
    original = data.get("tags", [])
    tags = original.copy()
    if inherited:
        print("Inherited tags  " + ", ".join(sorted(inherited)))
    print("Type a new tag or press Tab to choose one. Use -tag to remove it. Enter finishes.")
    while True:
        available = sorted(known.difference(tags, inherited), key=lambda tag: (tag.casefold(), tag))
        choices = ["+" + tag if tag.startswith(("-", "+", "?")) else tag for tag in available]
        choices.extend("-" + tag for tag in tags)
        answer = ask("Tag", ", ".join(tags) or "none", choices)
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
                print("Only tags on this album can be removed here.")
        else:
            tag = answer.removeprefix("+").strip()
            if tag in inherited or tag in tags:
                print("This tag already applies to the album.")
            elif tag:
                tags.append(tag)
                known.add(tag)
    if tags != original:
        if tags:
            data["tags"] = tags
        else:
            data.pop("tags", None)


def edit_album(directory):
    album = load_album(directory)
    path = album.directory / "manifest.json"
    data = album.manifest.copy()
    print(f"Album  {album.directory.relative_to(album.root)} ({len(album.photos)} included photos)")
    print("Enter keeps a setting. Type - to reset it. Ctrl-C cancels without saving.")
    print("For tags, sort order and cover photo, Tab completes and ? lists choices.")
    try:
        edit_field(data, "title", "Title", album.directory.name)
        description = "readme.md" if (album.directory / "readme.md").is_file() else "none"
        edit_field(data, "description", "Description", description)
        edit_tags(data, album.inherited_tags, library_tags(album.root))
        edit_field(data, "sort_order", "Sort order (taken, name, mtime, optional :rev)", album.inherited_sort,
                   sorted(SORTS))
        if album.photos or data.get("title_photo"):
            edit_field(data, "title_photo", "Cover photo", data.get("highlight_photo") or "automatic", album.photos)
        cover = data.get("title_photo", data.get("highlight_photo"))
        if cover and cover not in album.photos:
            raise LBXError(f"{path}: {cover} is not an included photo")
        validate_manifest(data, root=False, album=True)
        if data == album.manifest:
            print("No changes.")
            return
        print(f"\nChanges to {path}")
        for key in ("title", "description", "tags", "sort_order", "title_photo"):
            if data.get(key) != album.manifest.get(key):
                value = json.dumps(data[key], ensure_ascii=False) if key in data else "(reset)"
                print(f"  {key}  {value}")
        if ask("Save changes?", "y/N").lower() not in ("y", "yes"):
            print("Cancelled. No changes saved.")
            return
    except (KeyboardInterrupt, EOFError):
        raise LBXError("Cancelled. No changes saved.") from None

    if load_album(album.directory) != album:
        raise LBXError("Album changed during editing. No changes saved. Please try again.")
    write_json(path, data, mode=path.stat().st_mode & 0o777 if path.exists() else 0o644)
    print(f"Saved {path}")
    if (album.root / ".lbx/identity.json").is_file():
        print(f"Run lbx sync {shlex.quote(str(album.root))} to publish.")
    else:
        print(f"Run lbx init {shlex.quote(str(album.root))} before the first sync.")
