"""Evaluate effective access from either a local inventory or a published revision."""

import json
import sys
from datetime import datetime

from .credentials import active, permits
from .tree import permissions, visibility
from .util import LBXError


def key_info(key):
    expiry = key.get("expires_at")
    status = "active" if active(key) else "revoked" if expiry == 0 else "expired"
    return {"status": status, "expires_at": expiry}


def expiry_text(expiry):
    if expiry is None:
        return "no expiry"
    return datetime.fromtimestamp(expiry).astimezone().strftime("%Y-%m-%d %H:%M %Z")


class Access:
    def __init__(self, nodes, keys, revision=None):
        self.nodes = {node["path"]: node for node in sorted(nodes, key=lambda node: node["path"])}
        self.keys = {name: key_info(key) for name, key in sorted(keys.items())}
        self.active = {name for name, key in self.keys.items() if key["status"] == "active"}
        self.revision = revision

    @property
    def source(self):
        return f"Server revision {self.revision}" if self.revision else "Master"

    @property
    def albums(self):
        return [path for path, node in self.nodes.items() if node["kind"] == "album"]

    def local_group(self, path):
        node = self.nodes[path]
        parent = self.nodes.get(node["parent"])
        if len(node["acl"]) > (len(parent["acl"]) if parent else 0):
            return node["acl"][-1]
        return []

    def requirements(self, path):
        groups = []
        while path is not None:
            if group := self.local_group(path):
                groups.append({"path": path, "keys": group})
            path = self.nodes[path]["parent"]
        return groups[::-1]

    def unlocked(self, names):
        valid = self.active.intersection(names)
        return [
            path
            for path, node in self.nodes.items()
            if node["kind"] == "album" and node["acl"] and permits(node["enabled"], node["acl"], valid)
        ]

    def show_keys(self, args, names):
        if missing := set(names) - self.keys.keys():
            raise LBXError("Unknown keys: " + ", ".join(sorted(missing)))
        unlocked = self.unlocked(names)
        if args.paths or args.print0:
            for path in unlocked:
                sys.stdout.write(path + ("\0" if args.print0 else "\n"))
            return
        public = [path for path in self.albums if visibility(self.nodes[path]) == "Public"]
        assigned = {name: [path for path in self.nodes if name in self.local_group(path)] for name in names}
        if args.json:
            self.output(
                keys={name: self.keys[name] for name in names}, unlocked=unlocked, public=public, assigned=assigned
            )
            return
        print(self.source)
        for name, paths in assigned.items():
            locations = ", ".join(path or "." for path in paths) or "none"
            print(f"{name} [{self.keys[name]['status']}] · assigned at {locations}")
        print(f"Private albums unlocked together ({len(unlocked)})")
        for path in unlocked:
            print(f"  {path}")
        print(f"Public albums available to everyone ({len(public)})")

    def show_album(self, args, path):
        if args.paths or args.print0:
            raise LBXError("Select keys to list album paths")
        if path not in self.albums:
            raise LBXError(f"No such album: {path}")
        node = self.nodes[path]
        groups = self.requirements(path)
        alone = sorted(self.active.intersection(*node["acl"])) if node["enabled"] and groups else []
        if args.json:
            names = sorted({name for group in node["acl"] for name in group})
            self.output(
                album=path,
                visibility=visibility(node),
                requirements=groups,
                alone=alone,
                keys={name: self.keys[name] for name in names},
            )
            return
        print(f"{self.source} · {path} · {permissions(node, self.keys)}")
        for group in groups:
            print(f"  {group['path'] or '.'}  " + " OR ".join(group["keys"]))
        if node["enabled"] and groups:
            if alone:
                print("Works alone  " + ", ".join(alone))
            elif permits(True, node["acl"], self.active):
                print("A combination of keys is required.")
            else:
                print("No combination of active keys can open this album.")

    def output(self, **data):
        print(json.dumps({"revision": self.revision, **data}, ensure_ascii=False))

    def list_keys(self, as_json=False):
        if as_json:
            self.output(keys=self.keys)
            return
        print(self.source)
        if not self.keys:
            print("No sharing keys yet.")
        for name, key in self.keys.items():
            status = key["status"]
            expiry = key["expires_at"]
            if status == "active":
                status += ", " + ("expires " if expiry else "") + expiry_text(expiry)
            elif status == "expired":
                status += " " + expiry_text(expiry)
            print(f"{name}: {status}")

    def show(self, args):
        if args.subject:
            if args.key or args.album:
                raise LBXError("Choose a key or an album")
            if args.subject in self.keys and args.subject in self.albums:
                raise LBXError("Name matches both a key and an album. Use --key or --album.")
            if args.subject in self.keys:
                args.key = [args.subject]
            else:
                args.album = args.subject
        if args.json and (args.paths or args.print0):
            raise LBXError("Choose JSON or paths")
        if args.key:
            self.show_keys(args, args.key)
        elif args.album:
            self.show_album(args, args.album)
        else:
            raise LBXError("Supply a key or album, or choose one at a terminal")
