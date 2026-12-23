from urllib.parse import quote, unquote

from conftest import connect_to_test_server, source_id
from lbx.cli import main
from lbx.util import read_json, write_json


def test_inline_image_uses_the_named_entry_and_viewer_variants(deployed):
    app, repo, snapshot = deployed
    client = app.test_client()
    name = "été + #1.JPG"
    item = next(m for m in snapshot["media"] if m["filename"] == "fjord.jpg")
    snapshot["media"].append(dict(item, filename=name))
    snapshot["media"].append(dict(item, album="private/family", filename=name))
    repo.commit(snapshot, 1)

    path = "/_/raw/trips/norway/" + quote(name)
    token = source_id(repo, "fjord.jpg")
    image = client.get(path + "?size=thumb&fmt=jpeg")
    assert image.status_code == 200 and image.mimetype == "image/jpeg"
    assert image.headers["Content-Disposition"].startswith("inline;")
    assert image.data == client.get(f"/_/m/{token}?size=thumb&fmt=jpeg").data
    assert client.head(path).mimetype == "image/jpeg"
    assert client.get(path + "?size=unsupported").status_code == 400
    assert client.get(path + "?fmt=webp").status_code == 406
    assert client.get("/_/raw/trips/norway/missing.jpg").status_code == 404
    hidden = "/_/raw/private/family/" + quote(name)
    assert client.get(hidden).status_code == 404
    assert client.get(hidden + "?entry=trips/norway/fjord.jpg").status_code == 404


def test_download_checks_the_exact_album_entry(deployed, library, monkeypatch):
    app, repo, _ = deployed
    root, _, _ = library
    connect_to_test_server(monkeypatch, app)
    source = root / "trips/norway/fjord.jpg"
    (root / "private/family/confidential.jpg").write_bytes(source.read_bytes())
    dest = source.with_name("été + #1.JPG")
    dest.write_bytes(source.read_bytes())
    manifest = root / "manifest.json"
    write_json(manifest, dict(read_json(manifest), cache_formats=["jpeg", "webp"]))
    assert main(["sync", str(root)]) == 0

    client = app.test_client()
    token = source_id(repo, "fjord.jpg")
    url = "/_/m/" + token + "?download=1"
    assert token + ".jpg" in client.get(url).headers["Content-Disposition"]
    for entry in ("private/family/confidential.jpg", "private/family/secret.jpg", "old/alb.jpg"):
        assert client.get(url + "&entry=" + entry).status_code == 404

    photos = client.get("/trips/norway?tiles=1").json["photos"]
    photo = next(item for item in photos if item["filename"] == dest.name)
    for fmt, ext in (("jpeg", ".jpg"), ("webp", ".webp")):
        response = client.get(photo["download"] + "&fmt=" + fmt)
        assert response.status_code == 200
        header = unquote(response.headers["Content-Disposition"])
        assert header.startswith("attachment;") and "été + #1" + ext in header
        assert response.mimetype == "image/" + fmt
