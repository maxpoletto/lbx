import io

import pytest
from PIL import Image

from lbx.cli import initialize
from lbx.library import scan
from lbx.util import read_json, write_json
from lbx.web import create_app


def photo(path, color="#476b63", *, orientation=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGB", (600, 400), color)
    exif = Image.Exif()
    if orientation:
        exif[274] = orientation
    exif[272] = "Prototype Camera"
    exif[306] = "2025:06:01 10:30:00"
    image.save(path, exif=exif)


@pytest.fixture
def library(tmp_path):
    root = tmp_path / "master"
    credentials_path = initialize(root, name="Our photographs", author="A photographer")
    credentials = read_json(credentials_path)
    credentials["access"] = {
        "outer": {"token": "outer-secret-" + "a" * 32, "expires_at": None},
        "inner": {"token": "inner-secret-" + "b" * 32, "expires_at": None},
    }
    write_json(credentials_path, credentials, private=True)
    write_json(root / "trips/manifest.json", {"title": "Journeys", "tags": ["travel"]})
    write_json(root / "trips/norway/manifest.json", {
        "title": {"en": "Norway", "it": "Norvegia"}, "tags": ["summer"], "aliases": ["north"],
        "media": {"fjord.jpg": {"title": "A mountain morning", "caption": {"en": "Above the fjord", "it": "Sopra il fiordo"}}},
    })
    photo(root / "trips/norway/fjord.jpg")
    write_json(root / "private/manifest.json", {"title": "Secret folder", "visibility": "private", "access": ["outer"]})
    write_json(root / "private/family/manifest.json", {"title": "Secret album", "visibility": "private", "access": ["inner"]})
    photo(root / "private/family/secret.jpg", "#9b4463")
    return root, credentials_path, credentials


@pytest.fixture
def deployed(library, tmp_path):
    root, credentials_path, credentials = library
    app = create_app(tmp_path / "server", api_key="owner-" + "x" * 40)
    app.testing = True
    repo = app.extensions["lbx"]
    snapshot, files, _ = scan(root, credentials)
    for source_hash, path in files.items():
        repo.upload(source_hash, io.BytesIO(path.read_bytes()), path.stat().st_size)
    repo.commit(snapshot, 0)
    return app, repo, snapshot
