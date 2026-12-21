"""Local sharing key management and invitation prompts."""

import os
import secrets
import sys
import time
from datetime import datetime
from urllib.parse import urlencode

from .access import Access, expiry_text
from .album import ask
from .credentials import MAX_VIEWER_KEYS, credential_path, owner_command, permits, read_owner
from .grants import apply_changes, input_paths, preview
from .library import inventory
from .picker import choose_albums
from .urls import LOOPBACK_HOSTS, content_url, parse_server_url
from .util import LBXError, read_json, write_json


def interactive():
    return sys.stdin.isatty() and sys.stdout.isatty()


def require_terminal():
    if not interactive():
        raise LBXError("Supply all arguments or run interactively in a terminal")


def new_name(keys, supplied):
    while True:
        name = ask("New name (for example family)") if supplied is None else supplied
        if not name.strip() or name != name.strip() or not name.isprintable() or name in ("?", "-"):
            error = "Enter a nonempty name without surrounding whitespace."
        elif name in keys:
            error = "That name already exists. Use a new name to rotate a key."
        else:
            return name
        if supplied is not None:
            raise LBXError(error)
        print(error)


def expiry_date(days, interactive):
    while True:
        value = days
        if interactive and days is None:
            value = ask("Expire after how many days? Enter for no expiry") or None
        if value is None:
            return None
        try:
            if int(value) > 0:
                expiry = time.time() + int(value) * 86400
                datetime.fromtimestamp(expiry)  # Check the platform's date range.
                return expiry
        except (ValueError, OSError, OverflowError):
            pass
        if days is not None:
            raise LBXError("--expires must be a positive number of days within the supported date range")
        print("Enter a positive whole number of days or press Enter for no expiry.")


def choose_key(access):
    choices = sorted(access.active)
    if not choices:
        raise LBXError("No active keys. Create one with lbx access create.")
    while True:
        name = ask("Active key", choices=choices)
        if name in choices:
            return name
        print("Choose an active key.")


def edit_key(args, path, owner, access):
    keys = owner.setdefault("access", {})
    guided = args.key is None
    if guided:
        require_terminal()
    if args.action == "create":
        name = new_name(keys, args.key)
        expiry = expiry_date(args.expires, guided)
        if guided:
            print(f"Create key {name} with " + ("expiry " if expiry else "") + expiry_text(expiry))
    else:
        name = choose_key(access) if guided else args.key
        if name not in keys:
            raise LBXError(f"Unknown key: {name}")
        if name not in access.active:
            raise LBXError(f"{name} is revoked or expired")
        print(f"Revoke {name} everywhere after sync, including existing sessions.", file=sys.stderr)
        for location in access.nodes:
            group = access.local_group(location)
            if name in group and not (access.active - {name}).intersection(group):
                print(f"  {location or '.'} will have no active keys", file=sys.stderr)
        if not guided and not args.apply:
            print("Preview only. Repeat with --apply to revoke locally.", file=sys.stderr)
            return
    if guided and ask("Save changes?", "y/N").lower() not in ("y", "yes"):
        print("Cancelled. No changes saved.")
        return
    if read_json(path) != owner:
        raise LBXError("Owner credentials changed during editing. No changes saved. Please try again.")
    if args.action == "create":
        keys[name] = {"token": secrets.token_urlsafe(32), "expires_at": expiry}
    else:
        keys[name]["expires_at"] = 0
    write_json(path, owner, private=True)
    print(f"{'Created' if args.action == 'create' else 'Revoked'} {name} locally.")
    print(f"Run {owner_command('sync', args.root, args.credentials)} to publish the change.")


def manage_access(args, report):
    if report is not None:
        access = Access(report["nodes"], report["keys"], report["revision"])
    else:
        path = credential_path(args.root, args.credentials)
        owner = read_owner(args.root, path)
        keys = owner.get("access", {})
        if args.action is None:
            require_terminal()
            print("Tab completes choices. Type ? to list them. Ctrl-C cancels.")
            Access([], keys).list_keys()
            choices = ["show", "create", "grant", "remove", "revoke", "share"]
            while args.action not in choices:
                args.action = ask("Action (" + ", ".join(choices) + ") or Enter to finish", choices=choices)
                if not args.action:
                    return
        tree = None if args.action in ("create", "list") else inventory(args.root, owner)
        access = Access(tree.nodes if tree else [], keys)
        if args.action in ("create", "revoke"):
            return edit_key(args, path, owner, access)
        if args.action in ("grant", "remove"):
            return edit_grants(args, path, owner, tree, access)
        if args.action == "share":
            return share_link(args, owner, tree, access)

    if args.action == "list":
        return access.list_keys(args.json)
    if not (args.subject or args.key or args.album):
        require_terminal()
        if ask("Show by key or album?", "key", ["key", "album"]) == "album":
            args.album = ask("Album", choices=access.albums)
        else:
            args.key = [ask("Key", choices=list(access.keys))]
    access.show(args)


def edit_grants(args, owner_path, owner, tree, access):
    guided = not (args.albums or args.from0)
    if guided:
        require_terminal()
        name = args.key or choose_key(access)
        paths = choose_albums(
            [
                path
                for path in access.albums
                if access.nodes[path]["enabled"] and (args.action == "grant" or name in access.local_group(path))
            ]
        )
    else:
        if not args.key:
            raise LBXError("Supply a key name")
        name = args.key
        paths = input_paths(tree.root, access.albums, args.albums, args.from0)
    print(f"Master  {tree.root} · {args.action} {name}", file=sys.stderr)
    changes = preview(access, args.action, name, paths, reset_visibility=guided or args.reset_visibility)
    if not changes:
        print("No changes.", file=sys.stderr)
        return
    if guided:
        public = sum(not group and len(access.nodes[path]["acl"]) == 1 for path, group in changes.items())
        question = "Save changes?"
        if public:
            noun = "album" if public == 1 else "albums"
            question = f"Save all changes and make {public} {noun} public after sync?"
        if ask(question, "y/N").lower() not in ("y", "yes"):
            print("Cancelled. No changes saved.")
            return
    elif not args.apply:
        print("Preview only. Repeat with --apply to save locally.", file=sys.stderr)
        return
    apply_changes(tree, changes, owner_path, owner, name, args.action)
    print(
        f"Saved {len(changes)} albums. Run {owner_command('sync', args.root, args.credentials)} to publish.",
        file=sys.stderr,
    )


def select_destination(tree, path):
    nodes = {node["path"]: node for node in tree.nodes}
    albums = {album["path"]: photos for album, photos, _ in tree.albums}
    if path is not None and path not in nodes:
        aliases = {alias: node["path"] for node in tree.nodes for alias in node["aliases"] if alias not in nodes}
        parent, _, filename = path.rpartition("/")
        if path in aliases:
            path = aliases[path]
        elif parent in aliases:
            path = aliases[parent] + "/" + filename
    interactive = path is None
    if interactive:
        choices = [name or "." for name, node in nodes.items() if node["enabled"]]
    while True:
        if interactive:
            path = ask("Folder or album relative to the library root", ".", choices) or "."
        path = "" if path == "." else path
        node = nodes.get(path)
        if node and node["kind"] == "album" and node["enabled"] and interactive:
            names = [photo.name for photo, _ in albums[path]]
            if names:
                while True:
                    photo = ask("Photo filename (Enter for the whole album)", choices=names)
                    if not photo or photo in names:
                        break
                    print("Choose an included photo with Tab.")
                if photo:
                    path += "/" + photo
        elif not node:
            parent, _, filename = path.rpartition("/")
            if any(photo.name == filename for photo, _ in albums.get(parent, ())):
                node = nodes[parent]
        if node and node["enabled"]:
            return path, node
        error = "This destination is disabled." if node else "No such folder, album or included photo."
        if not interactive:
            raise LBXError(error)
        print(error)


def target_access(tree, node, available):
    if node["kind"] == "album":
        return node["acl"]
    # A folder link must also unlock an album or the collection will be hidden.
    prefix = node["path"] + "/" if node["path"] else ""
    optional = False
    restricted = {}
    for album, _, _ in tree.albums:
        if not album["enabled"] or not album["path"].startswith(prefix):
            continue
        if album["acl"] == node["acl"]:
            optional = True
        elif permits(True, album["acl"], available):
            restricted[album["path"]] = album["acl"]
    if not restricted:
        if not optional:
            raise LBXError("No enabled album here can be opened with the active keys.")
        return node["acl"]
    print("This folder contains albums with additional access requirements.")
    while True:
        hint = " (Enter to skip)" if optional else " (required to open the folder)"
        album = ask("Album to unlock" + hint, choices=sorted(restricted))
        if not album and optional:
            return node["acl"]
        if album in restricted:
            return restricted[album]
        print("Choose a listed album with Tab or type ? for the list.")


def choose_names(groups, available, names):
    for group in groups:
        if set(names).intersection(group):
            continue
        choices = sorted(available.intersection(group))
        if not choices:
            raise LBXError(
                "No active key for private access through " + ", ".join(group) + ". Check lbx access and the manifest."
            )
        if len(choices) == 1:
            names.append(choices[0])
            continue
        print("Choose one matching name from " + ", ".join(choices))
        while True:
            name = ask("Key name", choices=choices)
            if name in choices:
                names.append(name)
                break
            print("Choose a listed name.")


def link_server(server, prompt):
    if not prompt:
        return parse_server_url(server)
    while True:
        value = ask("Server URL for visitors", server) or server
        try:
            return parse_server_url(value)
        except LBXError as exc:
            print(exc)


def share_link(args, owner, tree, access):
    names = list(dict.fromkeys(args.key or []))
    if args.path is None:
        require_terminal()
    guided = args.path is None or (not names and interactive())
    if guided:
        print("Choose a link using local settings. Sync any changes before sharing.")
        print("Tab completes choices. Type ? to list them. Ctrl-C cancels.")
    path, node = select_destination(tree, args.path)
    for name in names:
        if name not in access.keys:
            raise LBXError(f"Unknown key: {name}")
        if name not in access.active:
            raise LBXError(f"Key {name} is revoked or expired")
    if guided:
        choose_names(target_access(tree, node, access.active), access.active, names)
    if len(names) > MAX_VIEWER_KEYS:
        raise LBXError(f"An invitation can contain at most {MAX_VIEWER_KEYS} keys")
    selected = set(names)
    folder = node["kind"] == "folder"
    prefix = node["path"] + "/" if node["path"] else ""
    if not permits(node["enabled"], node["acl"], selected):
        raise LBXError("Supply one --key for each private level")
    if folder and not any(
        album["path"].startswith(prefix) and permits(album["enabled"], album["acl"], selected)
        for album, _, _ in tree.albums
    ):
        raise LBXError("No enabled album here can be opened with these keys")

    server = args.url or args.server or os.getenv("LBX_SERVER") or owner["server"]
    parsed = link_server(server, guided and not args.url)
    destination = parsed.geturl() + content_url(path)
    if names:
        others = [p for p in access.unlocked(names) if not (p.startswith(prefix) if folder else p == node["path"])]
        print(
            f"These keys unlock {len(others)} other private albums for a new visitor. "
            "Existing sessions may have more keys.",
            file=sys.stderr,
        )
    if guided:
        print(f"Destination  {destination}")
        if parsed.hostname in LOOPBACK_HOSTS:
            print("This address works only on the computer running LBX.")
        if names:
            print("Included keys  " + ", ".join(names))
        else:
            print("This link is public and contains no keys.")
        if ask("Print link?", "y/N").lower() not in ("y", "yes"):
            print("Cancelled.")
            return
        print("Invitation URL")
    query = urlencode([("key", owner["access"][name]["token"]) for name in names])
    print(destination + ("?" + query if query else ""))
