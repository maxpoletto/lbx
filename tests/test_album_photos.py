import pytest

from conftest import photo, source_id
from lbx.db import Repository
from lbx.library import scan
from lbx.util import LBXError, write_json


def test_independent_highlight_and_title_photos(deployed, library):
    app, repo, _ = deployed
    root, _, credentials = library
    album = root / "trips/norway"
    photo(album / "alps.jpg", "#556677")
    client = app.test_client()

    def publish(**fields):
        write_json(album / "manifest.json", dict(sort_order="name:rev", **fields))
        snapshot, files, _ = scan(root, credentials)
        plan = repo.plan(snapshot)
        for sha in plan["missing"]:
            with files[sha].open("rb") as stream:
                repo.upload(sha, stream, files[sha].stat().st_size)
        repo.commit(snapshot, plan["revision"])

    publish(highlight_photo="fjord.jpg", title_photo="alps.jpg")
    first = "/_/m/" + source_id(repo, "alps.jpg")
    second = "/_/m/" + source_id(repo, "fjord.jpg")
    for url in ("/trips", "/", "/_/search?q=norway"):
        assert f'src="{second}?size=small"' in client.get(url).text
    page = client.get("/trips/norway").text
    assert f'class="album-banner" src="{first}?size=large"' in page
    assert page.count("data-photo=") == 2
    assert "album-banner" not in client.get("/trips").text

    # A title image alone never changes the lexicographic card selection.
    publish(title_photo="fjord.jpg")
    assert f'src="{first}?size=small"' in client.get("/trips").text
    assert f'class="album-banner" src="{second}?size=large"' in client.get("/trips/norway").text
    publish(highlight_photo=None, title_photo=None)
    assert f'src="{first}?size=small"' in client.get("/trips").text
    assert "album-banner" not in client.get("/trips/norway").text


@pytest.mark.parametrize("field", ["highlight_photo", "title_photo"])
def test_both_images_must_belong_to_the_album_after_filtering(deployed, library, field):
    _, repo, snapshot = deployed
    root, _, credentials = library
    write_json(root / "trips/norway/manifest.json", {field: "fjord.jpg", "filter": ["exclude:fjord.jpg"]})
    with pytest.raises(LBXError, match=field):
        scan(root, credentials)
    node = next(n for n in snapshot["nodes"] if n["path"] == "trips/norway")
    node[field] = "secret.jpg"
    with pytest.raises(LBXError, match=field):
        repo.commit(snapshot, 1)


def test_existing_server_and_legacy_client_keep_their_card_image(deployed):
    app, repo, snapshot = deployed
    for node in snapshot["nodes"]:
        del node["highlight_photo"]
        if node["path"] == "trips/norway":
            node["title_photo"] = "fjord.jpg"
    with repo.connect() as db:
        db.execute("ALTER TABLE nodes DROP COLUMN title_photo")
        db.execute("UPDATE nodes SET cover='fjord.jpg' WHERE path='trips/norway'")
    reopened = Repository(repo.data_dir, repo.storage)
    assert "album-banner" not in app.test_client().get("/trips/norway").text
    reopened.commit(snapshot, 1)
    with reopened.connect() as db:
        row = db.execute("SELECT cover,title_photo FROM nodes WHERE path='trips/norway'").fetchone()
        assert tuple(row) == ("fjord.jpg", None)
