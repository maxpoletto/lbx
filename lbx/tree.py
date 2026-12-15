"""Owner's view of every directory, including hidden albums."""

import json
from collections import Counter, defaultdict

from wcwidth import wcswidth

from .credentials import active
from .db import published_catalog
from .library import inventory
from .progress import ProgressDisplay


def permissions(node, keys):
    def describe(label):
        key = keys[label]
        name = json.dumps(label, ensure_ascii=False) if not label.isidentifier() or label in ("AND", "OR") else label
        if active(key):
            return name
        return name + (" [revoked]" if key["expires_at"] == 0 else " [expired]")

    if not node["acl"]:
        return "Public" if node["enabled"] else "Disabled"
    groups = []
    for group in node["acl"]:
        names = " OR ".join(map(describe, group))
        groups.append(f"({names})" if len(group) > 1 else names)
    status = "Private" if node["enabled"] else "Disabled"
    return status + " · " + " AND ".join(groups)


def print_tree(nodes, counts, keys):
    children = defaultdict(list)
    by_path = {node["path"]: node for node in nodes}
    # Each parent sorts before all its descendants. Roll up the album totals once.
    paths = sorted(by_path)
    for path in paths:
        if path:
            children[by_path[path]["parent"]].append(path)
    for path in reversed(paths):
        if path:
            counts[by_path[path]["parent"]] += counts[path]

    def rows(path, prefix="", branch=""):
        node = by_path[path]
        name = path.rpartition("/")[2] or "."
        directory = prefix + branch + name + ("/" if node["kind"] == "folder" else "")
        yield directory, f"{counts[path]:,}", permissions(node, keys)
        if branch:
            prefix += "│   " if branch == "├── " else "    "
        for child in children[path]:
            yield from rows(child, prefix, "└── " if child == children[path][-1] else "├── ")

    table = [("Directory", "Photos", "Access"), *rows("")]
    width = max(wcswidth(row[0]) for row in table)
    digits = max(len(row[1]) for row in table)
    for directory, count, access in table:
        padding = " " * (width - wcswidth(directory))
        print(f"{directory}{padding}  {count:>{digits}}  {access}")


def master_tree(root, credentials):
    with ProgressDisplay(compact=True) as progress:
        tree = inventory(root, credentials, progress=progress)
    counts = Counter({album["path"]: len(files) for album, files, _ in tree.albums})
    print_tree(tree.nodes, counts, credentials.get("access", {}))


def server_tree(data):
    with published_catalog(data) as (db, state):
        nodes = [
            dict(row, acl=json.loads(row["acl"]))
            for row in db.execute("SELECT path,parent,kind,enabled,acl FROM nodes")
        ]
        counts = Counter(dict(db.execute("SELECT album,count(*) FROM media GROUP BY album")))
        keys = {row["label"]: dict(row) for row in db.execute("SELECT label,expires_at FROM access_keys")}
    print(f"Server revision {state['revision']}")
    print_tree(nodes, counts, keys)
