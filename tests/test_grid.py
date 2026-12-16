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


def test_thumbnail_size_follows_closest_manifest(library, deployed):
    root, _, _ = library
    app, repo, _ = deployed
    client = app.test_client()
    album = root / "trips/norway"
    assert b'data-thumbnail-size="320"' in client.get("/trips/norway").data
    for directory, size in [(root, 240), (album.parent, 400), (album, 180)]:
        set_options(directory, thumbnail_size=size)
        publish_settings(library, repo)
        page = client.get("/trips/norway").data
        assert f'data-thumbnail-size="{size}"'.encode() in page
        assert f'sizes="min(50vw, {size}px)"'.encode() in page
    assert b'data-thumbnail-size="240"' in client.get("/_/search?q=mountain").data


@pytest.mark.parametrize("size", [True, "320", 128.5, None, 0, 63, 1601])
def test_invalid_thumbnail_size_rejected_locally_and_by_server(library, deployed, size):
    root, _, credentials = library
    _, repo, snapshot = deployed
    set_options(root, thumbnail_size=size)
    with pytest.raises(LBXError, match="thumbnail_size"):
        scan(root, credentials)
    snapshot["nodes"][0]["grid"]["thumbnail_size"] = size
    with pytest.raises(LBXError, match="thumbnail_size"):
        repo.plan(snapshot)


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
    assert square in client.get("/_/search?q=mountain").data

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


def test_caption_and_number_visibility_inherit_independently(library, deployed):
    root, _, _ = library
    app, repo, _ = deployed
    client = app.test_client()
    album = root / "trips/norway"
    url = "/trips/norway?lang=it"
    caption = b'<span class="photo-text">Sopra il fiordo</span>'
    number = b'<span class="photo-index">01</span>'
    page = client.get(url).data
    assert caption in page and number in page

    set_options(root, thumbnail_shape="square", show_captions=False, show_photo_numbers=False)
    publish_settings(library, repo)
    page = client.get(url).data
    assert b'class="photo-caption"' not in page
    assert b'"caption": "Sopra il fiordo"' in page
    assert b'alt="A mountain morning"' in page
    assert b"fjord.jpg" in client.get("/_/search?q=fiordo").data

    set_options(album.parent, show_photo_numbers=True)
    publish_settings(library, repo)
    page = client.get(url).data
    assert number in page and caption not in page

    set_options(album, show_captions=True, show_photo_numbers=False)
    publish_settings(library, repo)
    page = client.get(url).data
    assert caption in page and number not in page
    assert b'class="photo-grid square"' in page


@pytest.mark.parametrize("search", ["q=mountain", "tag=summer&view=photos"])
def test_search_uses_the_root_grid_and_localized_captions(library, deployed, search):
    root, _, _ = library
    app, repo, _ = deployed
    client = app.test_client()
    url = f"/_/search?{search}&lang=it"
    set_options(root, thumbnail_shape="square", thumbnail_size=220, show_captions=False, show_photo_numbers=False)
    set_options(root / "trips", thumbnail_shape="original", show_captions=True, show_photo_numbers=True)
    publish_settings(library, repo)
    page = client.get(url).data
    assert b'class="photo-grid square"' in page and b'data-thumbnail-size="220"' in page
    assert b'class="photo-caption"' not in page
    assert b'"caption": "Sopra il fiordo"' in page

    set_options(root, show_captions=True)
    publish_settings(library, repo)
    page = client.get(url).data
    assert b'class="photo-text">Sopra il fiordo</span>' in page
    assert b'class="photo-index"' not in page
    assert b'class="photo-index"' in client.get("/trips/norway").data


def test_empty_caption_never_reverts_to_title(library, deployed):
    app, repo, _ = deployed
    set_options(library[0] / "trips/norway", media={"fjord.jpg": {"caption": ""}})
    publish_settings(library, repo)
    page = app.test_client().get("/trips/norway").data
    assert b'class="photo-text"' not in page
    assert b'class="photo-index">01' in page


@pytest.mark.parametrize("key,value", [("show_captions", "false"), ("show_photo_numbers", 0)])
def test_label_settings_require_booleans(library, deployed, key, value):
    root, _, credentials = library
    _, repo, snapshot = deployed
    set_options(root / "trips", **{key: value})
    with pytest.raises(LBXError, match=key):
        scan(root, credentials)
    snapshot["nodes"][0]["grid"][key] = value
    with pytest.raises(LBXError, match=key):
        repo.plan(snapshot)
