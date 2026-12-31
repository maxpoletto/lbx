"""Owner's view of every directory, including hidden albums."""

import json
from collections import Counter, defaultdict

from wcwidth import wcswidth

from .credentials import active
from .db import published_catalog
from .progress import byte_size, quantity


def visibility(node):
    if node.get("excluded"):
        return "Excluded"
    if not node["enabled"]:
        return "Hidden"
    return "Private" if node["acl"] else "Public"


def permissions(node, keys):
    def describe(label):
        key = keys[label]
        name = json.dumps(label, ensure_ascii=False) if not label.isidentifier() or label in ("AND", "OR") else label
        if active(key):
            return name
        return name + (" [revoked]" if key["expires_at"] == 0 else " [expired]")

    status = visibility(node)
    if not node["acl"]:
        return status
    groups = []
    for group in node["acl"]:
        names = " OR ".join(map(describe, group))
        groups.append(f"({names})" if len(group) > 1 else names)
    return status + " · " + " AND ".join(groups)


def album_counts(albums, photos, *, mixed=False):
    album_unit = "album" if albums == 1 else "albums"
    photo_unit = "photo" if photos == 1 else "photos"
    if mixed:
        photo_unit = "item" if photos == 1 else "items"
    return f"{albums:,} {album_unit} ({photos:,} {photo_unit})"


def print_summary(nodes, photos, *, mixed=False):
    """Count each album and its included files once, using inherited settings."""
    groups = defaultdict(Counter)
    totals = Counter()
    for album in nodes:
        if album["kind"] != "album" or album.get("excluded"):
            continue
        top, _, rest = album["path"].partition("/")
        collection = top + "/" if rest else "(root)"
        status = visibility(album)
        for counts in (groups[collection], totals):
            counts[status, "albums"] += 1
            counts[status, "photos"] += photos[album["path"]]

    for node in nodes:
        if node.get("excluded"):
            print(f"Excluded from sync  {node['path']}")
    columns = ("Public", "Private", "Hidden")
    width = max(wcswidth(name) for name in ["Collection", *groups])
    print("Visibility by collection (albums / items)" if mixed else "Visibility by collection (albums / photos)")
    print("Collection".ljust(width), *(status.rjust(14) for status in columns), sep="  ")
    for name, counts in [*sorted(groups.items()), ("Total", totals)]:
        cells = [f"{counts[status, 'albums']:,} / {counts[status, 'photos']:,}" for status in columns]
        print(name + " " * (width - wcswidth(name)), *(cell.rjust(14) for cell in cells), sep="  ")
    if totals["Hidden", "albums"]:
        print("Sync includes hidden albums. Visitors cannot see them.")


def directory_rows(by_path):
    """Yield the path and indented tree label for each directory."""
    children = defaultdict(list)
    for path in sorted(by_path):
        if path:
            children[by_path[path]["parent"]].append(path)

    def rows(path, prefix="", branch=""):
        node = by_path[path]
        name = path.rpartition("/")[2] or "."
        directory = prefix + branch + name + ("/" if node["kind"] == "folder" else "")
        yield path, directory
        if branch:
            prefix += "│   " if branch == "├── " else "    "
        for child in children[path]:
            yield from rows(child, prefix, "└── " if child == children[path][-1] else "├── ")

    yield from rows("")


def print_tree(nodes, counts, keys, *, summary, mixed=False):
    if summary:
        print_summary(nodes, counts, mixed=mixed)
        return

    by_path = {node["path"]: node for node in nodes}
    # Each parent sorts before all its descendants. Roll up the album totals once.
    for path in sorted(by_path, reverse=True):
        if path:
            counts[by_path[path]["parent"]] += counts[path]
    table = [("Directory", "Items" if mixed else "Photos", "Access")]
    for path, directory in directory_rows(by_path):
        table.append((directory, f"{counts[path]:,}", permissions(by_path[path], keys)))
    width = max(wcswidth(row[0]) for row in table)
    digits = max(len(row[1]) for row in table)
    for directory, count, access in table:
        padding = " " * (width - wcswidth(directory))
        print(f"{directory}{padding}  {count:>{digits}}  {access}")


def print_selected_sizes(totals):
    print(
        f"Selected for sync · {quantity(totals.photos, 'photo')} ({byte_size(totals.photo_bytes)})"
        f" · {quantity(totals.videos, 'video')} ({byte_size(totals.video_bytes)})"
    )
    print(f"Total before deduplication · {byte_size(totals.size)} ({totals.size:,} bytes)")


def print_inventory(tree, credentials, *, summary):
    counts = Counter({album["path"]: len(files) for album, files, _ in tree.albums})
    print_tree(tree.nodes, counts, credentials.get("access", {}), summary=summary, mixed=bool(tree.videos))
    print_selected_sizes(tree.totals)


def published_report(data):
    """Materialize only the directory and key information an owner can inspect."""

    with published_catalog(data) as (db, state):
        nodes = [
            dict(row, acl=json.loads(row["acl"]))
            for row in db.execute("SELECT path,parent,kind,enabled,acl FROM nodes")
        ]
        counts = Counter(dict(db.execute("SELECT album,count(*) FROM media GROUP BY album")))
        keys = {
            row["label"]: {"expires_at": row["expires_at"]}
            for row in db.execute("SELECT label,expires_at FROM access_keys")
        }
        return {
            "revision": state["revision"],
            "site_id": json.loads(state["identity"])["site_id"],
            "synced_at": state["synced_at"],
            "nodes": nodes,
            "counts": counts,
            "mixed": "video" in json.loads(state["site"]),
            "keys": keys,
        }


def print_published(report, *, summary):
    print(f"Server revision {report['revision']}")
    print_tree(
        report["nodes"], Counter(report["counts"]), report["keys"], summary=summary, mixed=report.get("mixed", False)
    )
