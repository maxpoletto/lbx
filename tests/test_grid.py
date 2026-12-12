import pytest

from lbx.db import Repository
from lbx.library import scan
from lbx.util import LBXError, read_json, write_json


def set_options(directory, **options):
    path = directory / "manifest.json"
    write_json(path, {**read_json(path), **options})


def publish_settings(library, repo):
    root, _, credentials = library
    snapshot, _, _ = scan(root, credentials)
    plan = repo.plan(snapshot)
    assert not plan["missing"]
    repo.commit(snapshot, plan["revision"])


def test_thumbnail_shape_cascades_and_can_be_reset(library, deployed):
    root, _, _ = library
    app, repo, _ = deployed
    client = app.test_client()
    album = root / "trips/norway"
    square = b'class="photo-grid square"'
    assert square not in client.get("/trips/norway").data

    set_options(root, thumbnail_shape="square")
    publish_settings(library, repo)
    assert square in client.get("/trips/norway").data
    assert square not in client.get("/_/search?q=mountain").data

    set_options(album.parent, thumbnail_shape="original")
    publish_settings(library, repo)
    assert square not in client.get("/trips/norway").data
    set_options(album, thumbnail_shape="square")
    publish_settings(library, repo)
    assert square in client.get("/trips/norway/fjord.jpg").data

    (album / "manifest.json").unlink()
    (album.parent / "manifest.json").unlink()
    publish_settings(library, repo)
    assert square in client.get("/trips/norway").data


def test_existing_gallery_before_and_after_first_grid_sync(library, deployed):
    app, repo, _ = deployed
    with repo.connect() as db:
        db.execute("ALTER TABLE nodes DROP COLUMN grid")
    reopened = Repository(repo.data_dir, repo.storage)
    client = app.test_client()
    assert b'class="photo-grid"' in client.get("/trips/norway").data
    set_options(library[0], thumbnail_shape="square")
    publish_settings(library, reopened)
    assert b'class="photo-grid square"' in client.get("/trips/norway").data


def test_invalid_thumbnail_shape_rejected_locally_and_by_server(library, deployed):
    root, _, credentials = library
    _, repo, snapshot = deployed
    set_options(root, thumbnail_shape="oval")
    with pytest.raises(LBXError, match="thumbnail_shape"):
        scan(root, credentials)
    snapshot["nodes"][0]["grid"]["thumbnail_shape"] = []
    with pytest.raises(LBXError, match="thumbnail_shape"):
        repo.commit(snapshot, 1)
    assert repo.state()["revision"] == 1
