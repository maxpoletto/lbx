import copy
import io

from PIL import Image

from lbx.library import scan
from lbx.util import write_json
from conftest import photo


def source_id(repo, filename):
    with repo.connect() as db:
        return db.execute("SELECT s.public_id FROM sources s JOIN media m ON m.source_hash=s.hash WHERE m.filename=?", (filename,)).fetchone()[0]


def test_gallery_search_alias_and_localization(deployed):
    app, _, _ = deployed
    client = app.test_client()
    assert b"Our photographs" in client.get("/").data
    assert client.get("/north").headers["Location"] == "/trips/norway"
    assert client.get("/north/fjord.jpg").headers["Location"] == "/trips/norway/fjord.jpg"
    assert b"Norvegia" in client.get("/trips/norway?lang=it").data
    assert b"Sopra il fiordo" in client.get("/trips/norway?lang=it").data
    assert b"fjord.jpg" in client.get("/_/search?q=mountain").data
    assert b"fjord.jpg" in client.get("/_/search?tag=travel").data
    assert b"secret.jpg" not in client.get("/_/search?q=secret").data
    assert client.get('/_/search?q="OR%20NEAR(*)').status_code == 200


def test_viewer_omits_filename_fallbacks_and_keeps_authored_text(deployed):
    app, repo, snapshot = deployed
    client = app.test_client()
    photo = next(item for item in snapshot["media"] if item["filename"] == "fjord.jpg")

    def view(title, caption):
        photo.update(title=title, caption=caption)
        repo.commit(snapshot, repo.state()["revision"])
        page = client.get("/trips/norway/fjord.jpg?lang=it").get_data(as_text=True)
        return page, page.split("<noscript>")[1].split("</noscript>")[0]

    page, fallback = view("fjord", "fjord")
    assert 'class="photo-text">fjord</span>' in page
    assert '"has_title": false' in page and '"has_caption": false' in page
    assert "fjord" not in fallback

    page, fallback = view("fjord", {"en": "Morning", "it": "Mattina"})
    assert '"has_title": false' in page and '"has_caption": true' in page
    assert "<h2>" not in fallback and "<p>Mattina</p>" in fallback

    _, fallback = view("Morning", "Morning")
    assert "<h2>" not in fallback and "<p>Morning</p>" in fallback
    _, fallback = view("Morning", "fjord.jpg")
    assert "<h2>Morning</h2>" in fallback and "<p>" not in fallback


def test_nested_private_access_on_every_route(deployed, library):
    app, repo, _ = deployed
    _, _, credentials = library
    client = app.test_client()
    token = source_id(repo, "secret.jpg")
    assert b"Secret folder" not in client.get("/").data
    assert client.get("/private/family").status_code == 403
    assert client.get("/_/m/" + token).status_code == 404
    outer = credentials["access"]["outer"]["token"]
    inner = credentials["access"]["inner"]["token"]
    response = client.get("/private?key=" + outer)
    assert response.status_code == 303
    assert "key=" not in response.headers["Location"]
    assert b"Secret album" not in client.get("/private").data
    assert client.get("/private/family?key=" + inner).status_code == 303
    assert client.get("/private/family").status_code == 200
    response = client.get("/_/m/" + token)
    assert response.status_code == 200
    assert "no-store" in response.headers["Cache-Control"]
    assert "Cookie" in response.headers["Vary"]
    assert app.test_client().get("/_/m/" + token).status_code == 404


def test_public_descendant_still_requires_private_ancestor(deployed, library):
    app, repo, snapshot = deployed
    changed = copy.deepcopy(snapshot)
    next(n for n in changed["nodes"] if n["path"] == "private/family")["acl"] = [["outer"]]
    repo.commit(changed, 1)
    assert app.test_client().get("/private/family").status_code == 403
    _, _, credentials = library
    client = app.test_client()
    client.get("/private/family?key=" + credentials["access"]["outer"]["token"])
    assert client.get("/private/family").status_code == 200


def test_cookie_scope_revocation_and_expiry(deployed, library):
    app, repo, snapshot = deployed
    _, _, credentials = library
    client = app.test_client()
    outer = credentials["access"]["outer"]["token"]
    inner = credentials["access"]["inner"]["token"]
    response = client.get("/private/family?key=" + outer + "&key=" + inner, base_url="https://localhost")
    cookie = response.headers["Set-Cookie"]
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie and "Secure" in cookie
    assert client.get("/private/family", base_url="https://localhost").status_code == 200
    changed = copy.deepcopy(snapshot)
    changed["access"][0]["expires_at"] = 0
    repo.commit(changed, 1)
    assert client.get("/private/family", base_url="https://localhost").status_code == 403
    assert app.test_client().get("/?key=" + "invalid").status_code == 403


def test_size_cap_orientation_and_exif_stripping(deployed, library):
    app, repo, _ = deployed
    root, _, credentials = library
    manifest = {"version": "1", "name": "Our photographs", "max_size": 128}
    write_json(root / "manifest.json", manifest)
    photo(root / "trips/norway/portrait.jpg", "gold", orientation=6)
    snapshot, files, _ = scan(root, credentials)
    for source_hash in repo.plan(snapshot)["missing"]:
        path = files[source_hash]
        repo.upload(source_hash, io.BytesIO(path.read_bytes()), path.stat().st_size)
    repo.commit(snapshot, 1)
    token = source_id(repo, "portrait.jpg")
    client = app.test_client()
    for size in ("thumb", "large", "original"):
        response = client.get(f"/_/m/{token}?size={size}&fmt=jpeg")
        with Image.open(io.BytesIO(response.data)) as image:
            assert max(image.size) <= 128
            assert image.height > image.width
            assert not image.getexif()
    assert client.get(f"/_/m/{token}?size=999999").status_code == 400
    assert client.get(f"/_/m/{token}?fmt=html").status_code == 400
    assert client.get(f"/_/m/{token}?fmt=webp").mimetype == "image/webp"


def test_photo_names_with_same_stem_and_escaped_caption(deployed, library):
    app, repo, _ = deployed
    root, _, credentials = library
    photo(root / "trips/norway/fjord.png", "yellow")
    snapshot, files, _ = scan(root, credentials)
    for item in snapshot["media"]:
        item["caption"] = '<script>alert("xss")</script>'
    for source_hash in repo.plan(snapshot)["missing"]:
        path = files[source_hash]
        repo.upload(source_hash, io.BytesIO(path.read_bytes()), path.stat().st_size)
    repo.commit(snapshot, 1)
    client = app.test_client()
    assert client.get("/trips/norway/fjord.jpg").status_code == 200
    response = client.get("/trips/norway/fjord.png")
    assert response.status_code == 200
    assert b'<script>alert("xss")</script>' not in response.data
    assert b"\\u003cscript\\u003e" in response.data


def test_real_paths_take_priority_over_aliases(deployed, library):
    app, repo, _ = deployed
    root, _, credentials = library
    write_json(root / "north/manifest.json", {"title": "Real North"})
    snapshot, _, warnings = scan(root, credentials)
    assert any("shadowed" in warning for warning in warnings)
    repo.commit(snapshot, 1)
    response = app.test_client().get("/north")
    assert response.status_code == 200
    assert b"Real North" in response.data


def test_privacy_headers_robots_and_reserved_routes(deployed):
    app, _, _ = deployed
    client = app.test_client()
    for path in ("/", "/missing", "/_/health", "/_/static/gallery.css"):
        response = client.get(path)
        assert response.headers["X-Robots-Tag"] == "noindex, nofollow"
        assert response.headers["Referrer-Policy"] == "no-referrer"
    assert b"Disallow: /" in client.get("/robots.txt").data
    assert client.get("/_/c/known-hash").status_code == 404
    assert client.get("/static/gallery.css").status_code == 404


def test_album_pagination_and_photo_deep_link(deployed, library):
    app, repo, _ = deployed
    root, _, credentials = library
    path = root / "trips/norway/fjord.jpg"
    for number in range(52):
        (path.parent / f"extra-{number:02d}.jpg").write_bytes(path.read_bytes())
    snapshot, _, _ = scan(root, credentials)
    repo.commit(snapshot, 1)
    response = app.test_client().get("/trips/norway/extra-51.jpg?sort=name")
    assert response.status_code == 200
    assert b'"page": 2' in response.data
    assert b'"selected": "extra-51.jpg"' in response.data
    assert b'class="photo-index">49</span>' in response.data
    assert b'class="photo-index">53</span>' in response.data


def test_markdown_is_safe(deployed):
    app, repo, snapshot = deployed
    changed = copy.deepcopy(snapshot)
    next(n for n in changed["nodes"] if n["path"] == "trips/norway")["description"] = '<img src=x onerror=alert(1)>\n\n[Click](javascript:alert(1))'
    repo.commit(changed, 1)
    response = app.test_client().get("/trips/norway")
    assert b"<img src=x" not in response.data
    assert b'href="javascript:' not in response.data


def test_disabled_alias_is_unavailable(deployed):
    app, repo, snapshot = deployed
    changed = copy.deepcopy(snapshot)
    next(n for n in changed["nodes"] if n["path"] == "trips/norway")["enabled"] = False
    repo.commit(changed, 1)
    assert app.test_client().get("/north").status_code == 404


def test_manifestless_album_keeps_private_ancestor_access(deployed, library):
    app, repo, _ = deployed
    root, _, credentials = library
    token = source_id(repo, "secret.jpg")
    (root / "private/family/manifest.json").unlink()
    snapshot, _, _ = scan(root, credentials)
    repo.commit(snapshot, repo.state()["revision"])
    client = app.test_client()
    assert client.get("/private/family").status_code == 403
    assert client.get("/_/m/" + token).status_code == 404
    client.get("/private/family?key=" + credentials["access"]["outer"]["token"])
    assert client.get("/private/family").status_code == 200
    assert client.get("/_/m/" + token).status_code == 200


def test_unsynced_home_explains_setup_then_displays_synced_library(library, tmp_path):
    from lbx.web import create_app

    root, _, credentials = library
    app = create_app(tmp_path / "fresh-server", api_key="owner-" + "x" * 40)
    client = app.test_client()
    home = client.get("/")
    assert home.status_code == 200
    assert b"No library synced yet" in home.data
    assert b"successful sync" in home.data
    assert str(tmp_path).encode() not in home.data
    assert client.get("/missing").status_code == 404

    repo = app.extensions["lbx"]
    snapshot, files, _ = scan(root, credentials)
    for source_hash, path in files.items():
        repo.upload(source_hash, io.BytesIO(path.read_bytes()), path.stat().st_size)
    repo.commit(snapshot, 0)
    home = client.get("/")
    assert home.status_code == 200
    assert b"No library synced yet" not in home.data
    assert b"Our photographs" in home.data


def test_synced_empty_library_is_not_an_unsynced_server(tmp_path):
    from lbx.cli import initialize
    from lbx.util import read_json
    from lbx.web import create_app

    root = tmp_path / "empty-library"
    credentials_path = initialize(root)
    snapshot, _, _ = scan(root, read_json(credentials_path))
    app = create_app(tmp_path / "server", api_key="owner-" + "x" * 40)
    app.extensions["lbx"].commit(snapshot, 0)

    home = app.test_client().get("/")
    assert home.status_code == 200
    assert b"No library synced yet" not in home.data
    assert b"No albums yet" in home.data
