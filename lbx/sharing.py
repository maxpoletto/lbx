"""Local sharing key management and invitation prompts."""

import secrets
import shlex
import time
from datetime import datetime

from .album import ask
from .credentials import active, credential_path, read_owner
from .util import LBXError, read_json, write_json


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
    print(f"Run lbx sync {shlex.quote(str(args.root))} to publish the change.")
