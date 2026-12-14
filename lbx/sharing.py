"""Local sharing key management and invitation prompts."""

import os
import secrets
import time
from datetime import datetime
from urllib.parse import urlencode, urlparse

from .album import ask
from .credentials import active, credential_path, owner_command, read_owner
from .library import inventory
from .util import LBXError, clean_path, read_json, write_json
from .web import content_url


def expiry_text(expiry):
    if expiry is None:
        return "no expiry"
    return datetime.fromtimestamp(expiry).astimezone().strftime("%Y-%m-%d %H:%M %Z")


def list_keys(keys):
    if not keys:
        print("No sharing keys yet.")
    for label, key in sorted(keys.items()):
        expiry = key.get("expires_at")
        if expiry == 0:
            status = "revoked"
        elif active(key):
            status = "active, " + ("expires " if expiry else "") + expiry_text(expiry)
        else:
            status = "expired " + expiry_text(expiry)
        print(f"{label}: {status}")


def new_label(keys, label):
    while True:
        name = ask("New label (for example family)") if label is None else label
        if not name.strip() or name != name.strip() or not name.isprintable() or name in ("?", "-"):
            error = "Enter a nonempty label without surrounding whitespace."
        elif name in keys:
            error = "That label already exists. Use a new label to rotate a key."
        else:
            return name
        if label is not None:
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


def manage_keys(args):
    path = credential_path(args.root, args.credentials)
    owner = read_owner(args.root, path)
    keys = owner.get("access", {})
    action = args.action
    if action == "list":
        list_keys(keys)
        return
    interactive = action == "manage" or args.label is None
    if interactive:
        print("Sharing keys unlock private content. Only their labels go in manifests.")
        print("Tab completes choices. Type ? to list them. Ctrl-C cancels.")
        list_keys(keys)
        if action == "manage":
            while True:
                action = ask("Create or revoke a key? Enter to finish", choices=["create", "revoke"]).lower()
                if action in ("", "list"):
                    return
                if action in ("create", "revoke"):
                    break
                print("Choose create or revoke.")

    if action == "create":
        label = new_label(keys, args.label)
        expiry = expiry_date(args.expires, interactive)
        if interactive:
            print(f"Create key {label} with " + ("expiry " if expiry else "") + expiry_text(expiry))
    else:
        label = args.label
        if interactive:
            choices = sorted(name for name, key in keys.items() if active(key))
            if not choices:
                print("There are no active keys to revoke.")
                return
            while label not in choices:
                label = ask("Active label to revoke", choices=choices)
                if label not in choices:
                    print("Choose an active label.")
            print(f"After sync, links and sessions using {label} will lose access through this key.")
        if label not in keys:
            raise LBXError("Unknown access label")

    if interactive and ask("Save changes?", "y/N").lower() not in ("y", "yes"):
        print("Cancelled. No changes saved.")
        return
    if read_json(path) != owner:
        raise LBXError("Owner credentials changed during editing. No changes saved. Please try again.")
    if action == "create":
        keys[label] = {"token": secrets.token_urlsafe(32), "expires_at": expiry}
    else:
        keys[label]["expires_at"] = 0
    owner["access"] = keys
    write_json(path, owner, private=True)
    if action == "create":
        print(f"Created {label}." if interactive else f"Created {label}. Token: {keys[label]['token']}")
        print("Use lbx album to set private visibility and assign this label.")
    else:
        print("Key revoked locally.")
    print(f"Run {owner_command('sync', args.root, args.credentials)} to publish the change.")


def select_destination(tree, path):
    nodes = {node["path"]: node for node in tree.nodes}
    albums = {album["path"]: photos for album, photos, _ in tree.albums}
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
        elif all(available.intersection(group) for group in album["acl"]):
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


def choose_labels(groups, available, labels):
    for group in groups:
        if set(labels).intersection(group):
            continue
        choices = sorted(available.intersection(group))
        if not choices:
            raise LBXError("No active key for private access through " + ", ".join(group)
                           + ". Check lbx access and the manifest.")
        if len(choices) == 1:
            labels.append(choices[0])
            continue
        print("Choose one matching label from " + ", ".join(choices))
        while True:
            label = ask("Key label", choices=choices)
            if label in choices:
                labels.append(label)
                break
            print("Choose a listed label.")


def link_server(server, prompt):
    while True:
        value = server
        if prompt:
            value = ask("Server URL for visitors", server) or server
        try:
            parsed = urlparse(value)
            if (parsed.scheme in ("http", "https") and parsed.hostname and parsed.username is None
                    and "?" not in value and "#" not in value and not any(c.isspace() for c in value)
                    and parsed.port != 0):
                return value.rstrip("/")
        except ValueError:
            pass
        error = "Enter an HTTP or HTTPS server URL without credentials, query or fragment."
        if not prompt:
            raise LBXError(error)
        print(error)


def share_link(args, owner):
    keys = owner.get("access", {})
    labels = list(dict.fromkeys(args.label or []))
    path = args.path
    guided = path is None or not labels
    if guided:
        print("Choose a link using local settings. Sync any changes before sharing.")
        print("Tab completes choices. Type ? to list them. Ctrl-C cancels.")
        tree = inventory(args.root, owner)
        path, node = select_destination(tree, path)
        available = {name for name, key in keys.items() if active(key)}
        choose_labels(target_access(tree, node, available), available, labels)
    else:
        # Preserve the direct form for scripts, aliases and paths on the server.
        path = clean_path("" if path == "." else path, empty=True)

    server = args.server or os.getenv("LBX_SERVER") or owner["server"]
    destination = link_server(server, guided and not args.server) + content_url(path)
    for label in labels:
        if label not in keys:
            raise LBXError(f"Unknown access label: {label}")
        if not active(keys[label]):
            raise LBXError(f"Access label {label} is revoked or expired")
    if guided:
        print(f"Destination  {destination}")
        if urlparse(destination).hostname in ("localhost", "127.0.0.1", "::1"):
            print("This address works only on the computer running LBX.")
        if labels:
            print("Included keys  " + ", ".join(labels))
            print("Anyone with this link can use these keys wherever they grant access.")
        else:
            print("This link is public and contains no keys.")
        if ask("Print link?", "y/N").lower() not in ("y", "yes"):
            print("Cancelled.")
            return
        print("Link ready. No message was sent.")
    query = urlencode([("key", keys[label]["token"]) for label in labels])
    print(destination + ("?" + query if query else ""))
