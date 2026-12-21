"""A self-contained demo; viewing and reseeding it never contacts an image service."""

import io
import os
import secrets
import shutil
from pathlib import Path

from . import profiles
from .cli import initialize
from .db import Repository
from .images import DEFAULT_MAX_SIZE, display_upload
from .library import scan
from .storage import FilesystemStorage
from .util import read_json, write_json


def prepare_demo(directory, *, server=None):
    directory = Path(directory).resolve()
    root = directory / "library"
    if not (root / "manifest.json").exists():
        credentials_path = initialize(root, name="LBX demo")
        credentials = read_json(credentials_path)
        credentials["access"]["family"] = {"token": secrets.token_urlsafe(32), "expires_at": None}
        write_json(credentials_path, credentials, private=True)
        write_json(
            root / "manifest.json",
            {
                "version": "1",
                "site_id": credentials["site_id"],
                "name": "LBX demo",
                "default_enabled": True,
                "author": "",
                "title": "Photo library",
                "max_size": DEFAULT_MAX_SIZE,
                "sort_order": "name",
                "featured_tags": ["forest", "water", "coast", "mountains", "outdoors", "family"],
                "filter": ["include:*"],
            },
        )
        assets = Path(__file__).parent / "demo_assets"
        credits = {entry["file"]: entry for entry in read_json(assets / "credits.json")}
        folders = {
            "journeys": {"title": "Travel", "description": "Coasts, rivers, and mountains.", "tags": ["travel"]},
            "closer-to-home": {"title": "Walks", "description": "Forests and lakes.", "tags": ["outdoors"]},
            "wild-places": {"title": "Landscapes", "description": "Mountain and coastal views.", "tags": ["landscape"]},
            "keepsakes": {"title": "Private albums", "visibility": "private", "access": ["family"]},
        }
        for path, manifest in folders.items():
            write_json(root / path / "manifest.json", manifest)
        albums = [
            (
                "journeys/norway",
                "Mountains and rivers",
                "Fjords, mountain ridges, and waterfalls.",
                [1015, 29, 15],
                ["Fjord", "Mountain ridge", "Waterfall"],
                ["mountains", "water"],
            ),
            (
                "journeys/the-long-way-home",
                "Coast",
                "Coastal views and lakes.",
                [37, 16, 10],
                ["Rocky coastline", "Coastal view", "Lake and forest"],
                ["coast"],
            ),
            (
                "closer-to-home/quiet-mornings",
                "Lakes",
                "Water and woodland.",
                [10, 16, 28],
                ["Lake shore", "Waterfront", "Woodland"],
                ["water"],
            ),
            (
                "closer-to-home/forest-walks",
                "Forest walks",
                "Forests and rivers.",
                [28, 15, 10],
                ["Forest", "Waterfall", "Lake"],
                ["forest"],
            ),
            (
                "wild-places/above-the-clouds",
                "Mountain views",
                "Mountain and coastal landscapes.",
                [29, 1015, 37],
                ["Mountain valley", "Fjord overlook", "Coast"],
                ["mountains"],
            ),
            (
                "keepsakes/a-weekend-away",
                "Family weekend",
                "A private sample album.",
                [57],
                ["Private photo"],
                ["family"],
            ),
        ]
        for album_index, (path, title, description, ids, titles, tags) in enumerate(albums):
            destination = root / path
            destination.mkdir(parents=True, exist_ok=True)
            metadata = {}
            for index, (photo_id, photo_title) in enumerate(zip(ids, titles, strict=True)):
                filename = f"{index + 1:02d}-{photo_title.lower().replace('?', '').replace(' ', '-')}.jpg"
                shutil.copyfile(assets / f"{photo_id}.jpg", destination / filename)
                # Fixed dates keep initial ordering deterministic across reinstalls.
                stamp = 1750000000 - album_index * 86400 + index * 60
                os.utime(destination / filename, (stamp, stamp))
                credit = credits[f"{photo_id}.jpg"]
                metadata[filename] = {
                    "title": photo_title,
                    "caption": f"Demo photograph by {credit['author']}. {credit['url']}",
                }
            write_json(
                destination / "manifest.json",
                {
                    "title": title,
                    "description": description,
                    "tags": tags,
                    "media": metadata,
                    "aliases": ["norway"] if path == "journeys/norway" else [],
                    "highlight_photo": next(iter(metadata)),
                    "title_photo": "02-mountain-ridge.jpg" if path == "journeys/norway" else None,
                },
            )
    credentials_path = profiles.config_path(profiles.identity_id(root))
    credentials = profiles.for_root(root)
    if server is not None and credentials.get("server") != server:
        credentials["server"] = server
        write_json(credentials_path, credentials, private=True)
    snapshot, files, _ = scan(root, credentials)
    repository = Repository(directory / "server", FilesystemStorage(directory / "server/objects"))
    plan = repository.plan(snapshot)
    for source_hash in plan["missing"]:
        path = files[source_hash]
        if plan["upload_mode"] == "display":
            bound = snapshot["site"]["max_size"]
            sha, data = display_upload(path, source_hash, bound)
            repository.upload(sha, io.BytesIO(data), len(data), master_hash=source_hash, display_size=bound)
        else:
            with path.open("rb") as stream:
                repository.upload(source_hash, stream, path.stat().st_size)
    repository.commit(snapshot, plan["revision"])
    return credentials_path
