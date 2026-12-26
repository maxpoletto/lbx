import json

import pytest

from lbx.library import scan
from lbx.util import LBXError, write_json


def suggestions(page):
    data = page.split('id="search-data">', 1)[1].split("</script>", 1)[0]
    return json.loads(data)


def test_collection_with_only_disabled_albums_disappears_after_sync(deployed, library):
    app, repo, _ = deployed
    root, _, credentials = library
    client = app.test_client()
    path = root / "2002/winter/holiday"
    path.mkdir(parents=True)
    (path / "snow.jpg").write_bytes((root / "trips/norway/fjord.jpg").read_bytes())

    def publish(enabled):
        write_json(path / "manifest.json", {"hidden": not enabled})
        snapshot, _, _ = scan(root, credentials)
        repo.commit(snapshot, repo.state()["revision"])

    publish(True)
    assert b'href="/2002"' in client.get("/").data
    assert b'href="/2002/winter"' in client.get("/2002").data
    publish(False)
    for url in ("/", "/?section=collections", "/trips/norway", "/_/search?q=snow"):
        assert b"/2002" not in client.get(url).data
    assert client.get("/2002").status_code == 404
    assert client.get("/2002/winter").status_code == 404
    publish(True)
    assert client.get("/2002").status_code == 200
    assert b'href="/2002"' in client.get("/").data


def test_collection_visibility_depends_on_access_to_descendant_albums(deployed, library):
    app, repo, snapshot = deployed
    _, _, credentials = library
    # A public folder with only a private descendant must stay out of guest navigation.
    next(n for n in snapshot["nodes"] if n["path"] == "private")["acl"] = []
    repo.commit(snapshot, 1)
    guest, shared = app.test_client(), app.test_client()
    assert guest.get("/private").status_code == 404
    assert guest.get("/private/family").status_code == 403
    shared.get("/?key=" + credentials["access"]["outer"]["token"])
    assert b"Secret folder" not in shared.get("/").data
    shared.get("/?key=" + credentials["access"]["inner"]["token"])
    assert b'class="collection-nav"' not in guest.get("/trips").data
    assert b'rel="prev" href="/private"' in shared.get("/trips").data
    assert b"Secret folder" in shared.get("/").data
    assert b"Secret album" in shared.get("/private").data
    assert b"Secret folder" not in guest.get("/").data
    snapshot["access"][0]["expires_at"] = 0
    repo.commit(snapshot, 2)
    assert b"Secret folder" not in shared.get("/").data
    assert shared.get("/private").status_code == 404
    assert b'class="collection-nav"' not in shared.get("/trips").data


def test_nested_collection_links_follow_visible_siblings_across_pages(deployed):
    app, repo, snapshot = deployed
    folder = next(n for n in snapshot["nodes"] if n["path"] == "trips")
    album = next(n for n in snapshot["nodes"] if n["path"] == "trips/norway")
    for year in range(2000, 2027):
        path = f"trips/{year}"
        snapshot["nodes"].append(dict(folder, path=path, parent="trips", title=str(year)))
        snapshot["nodes"].append(dict(album, path=path + "/album", parent=path, enabled=year != 2024, aliases=[]))
    repo.commit(snapshot, 1)
    client = app.test_client()
    page = client.get("/trips/2023?lang=it").text
    assert 'rel="prev" href="/trips/2022?lang=it"' in page
    assert 'rel="next" href="/trips/2025?lang=it"' in page
    assert 'rel="prev"' not in client.get("/trips/2000").text
    assert 'rel="next"' not in client.get("/trips/2026").text
    assert "collection-nav" not in client.get("/trips/2026/album").text


def test_nested_empty_collections_are_removed_before_pagination(deployed):
    app, repo, snapshot = deployed
    folder = next(n for n in snapshot["nodes"] if n["path"] == "trips")
    album = next(n for n in snapshot["nodes"] if n["path"] == "trips/norway")
    for i in range(24):
        path = f"trips/hidden-{i}"
        snapshot["nodes"].append(dict(folder, path=path, parent="trips", title=f"Hidden {i}"))
        snapshot["nodes"].append(dict(album, path=path + "/album", parent=path, enabled=False, aliases=[]))
    repo.commit(snapshot, 1)
    page = app.test_client().get("/trips").get_data(as_text=True)
    assert "Hidden" not in page and "Page 1 of" not in page
    assert 'href="/trips/norway"' in page


def test_suggestions_include_nested_localized_collections_and_photo_tags(deployed):
    app, repo, snapshot = deployed
    folder = next(n for n in snapshot["nodes"] if n["path"] == "trips")
    snapshot["nodes"].append(
        dict(
            folder, path="trips/città & laghi", parent="trips", title={"en": "Cities and lakes", "it": "Città e laghi"}
        )
    )
    # A visible album can have no photographs yet.
    album = next(n for n in snapshot["nodes"] if n["path"] == "trips/norway")
    snapshot["nodes"].append(
        dict(album, path="trips/città & laghi/como", parent="trips/città & laghi", title="Como", aliases=[])
    )
    name = "Lacs & rivières </script> #1"
    next(m for m in snapshot["media"] if m["album"] == "trips/norway")["tags"].append(name)
    repo.commit(snapshot, 1)
    client = app.test_client()
    result = client.get("/?lang=it").get_data(as_text=True)
    choices = suggestions(result)
    assert ["Città e laghi", "/trips/citt%C3%A0%20%26%20laghi"] in choices["collections"]
    assert name in choices["tags"] and name not in result
    assert "Secret folder" not in result
    assert b'class="cover album-card"' in client.get("/_/search", query_string={"tag": name}).data


def test_tag_menu_uses_visible_photos_and_manifest_order(deployed, library):
    app, repo, snapshot = deployed
    client = app.test_client()
    home = client.get("/").get_data(as_text=True)
    assert home.index("collections-title") < home.index("tags-title") < home.index("albums-title")
    assert home.index("?tag=summer") < home.index("?tag=travel")
    assert 'class="more' not in home

    private = next(m for m in snapshot["media"] if m["album"] == "private/family")
    private["tags"] = ["unpublished", "summer"]
    snapshot["site"]["featured_tags"] = ["travel", "unpublished", "missing", "summer"]
    repo.commit(snapshot, 1)
    with repo.connect() as db:
        token = db.execute("SELECT public_id FROM sources WHERE hash=?", (private["source_hash"],)).fetchone()[0]

    def public_results():
        for path in ("/", "/?section=tags", "/trips/norway", "/_/search?q=summer"):
            result = client.get(path).get_data(as_text=True)
            assert "unpublished" not in result and token not in result
            assert "missing" not in result
            assert result.index("?tag=travel") < result.index("?tag=summer")
            assert "summer<span>1</span>" in result

    public_results()
    shared = app.test_client()
    for label in ("outer", "inner"):
        shared.get("/?key=" + library[2]["access"][label]["token"])
    home = shared.get("/").get_data(as_text=True)
    assert home.index("?tag=travel") < home.index("?tag=unpublished") < home.index("?tag=summer")
    assert "summer<span>2</span>" in home and token in home
    public_results()

    private_node = next(n for n in snapshot["nodes"] if n["path"] == "private/family")
    private_node["enabled"] = False
    repo.commit(snapshot, 2)
    assert "unpublished" not in shared.get("/").get_data(as_text=True)


def test_featured_tags_filter_browsing_without_affecting_search(deployed):
    app, repo, snapshot = deployed
    client = app.test_client()
    snapshot["site"]["featured_tags"] = ["summer"]
    repo.commit(snapshot, 1)
    home = client.get("/").get_data(as_text=True)
    assert home.count("?tag=summer") == 2
    assert "?tag=travel" not in home
    snapshot["site"]["featured_tags"] = []
    repo.commit(snapshot, 2)
    home = client.get("/").get_data(as_text=True)
    assert "tags-menu" not in home and "tags-title" not in home
    assert suggestions(home)["tags"] == ["summer", "travel"]
    assert b"fjord.jpg" in client.get("/_/search?tag=summer&view=photos").data

    snapshot["site"]["featured_tags"] = ["summer", "summer"]
    with pytest.raises(LBXError, match="featured_tags"):
        repo.plan(snapshot)


def test_each_more_link_paginates_its_own_section(deployed):
    app, repo, snapshot = deployed
    folder = next(n for n in snapshot["nodes"] if n["path"] == "trips")
    album = next(n for n in snapshot["nodes"] if n["path"] == "trips/norway")
    photo = next(m for m in snapshot["media"] if m["album"] == "trips/norway")
    for i in range(34):
        path = f"section-{i:02}"
        snapshot["nodes"].append(dict(folder, path=path, title=path))
        snapshot["nodes"].append(dict(album, path=path + "/album", parent=path, title=f"Album {i}", aliases=[]))
        snapshot["media"].append(dict(photo, album=path + "/album", tags=[f"tag-{i:02}"], mtime=i))
    repo.commit(snapshot, 1)
    client = app.test_client()
    home = client.get("/").get_data(as_text=True)
    assert 'href="/section-33"' in home  # The menu includes every collection.
    assert home.index("Album 33") < home.index("Album 32")
    for kind, card, remaining in [("collections", "folder", 11), ("tags", "tag", 12), ("albums", "album", 11)]:
        assert home.count(f'class="cover {card}-card"') == 12
        assert f'href="/?section={kind}"' in home
        first = client.get(f"/?section={kind}").get_data(as_text=True)
        assert first.count('class="cover ') == first.count(f'class="cover {card}-card"') == 24
        assert f"?section={kind}&amp;page=2" in first
        second = client.get(f"/?section={kind}&page=2").get_data(as_text=True)
        assert second.count(f'class="cover {card}-card"') == remaining
        assert f"?section={kind}&amp;page=1" in second
        batch = client.get(f"/?section={kind}&page=2&tiles=1").json
        assert batch["blocks"][kind].count(f'class="cover {card}-card"') == remaining
        assert batch["total"] == 24 + remaining
    assert client.get("/?section=unknown").status_code == 404


def test_album_arrows_follow_visible_siblings_and_stop_at_the_edges(deployed, library):
    app, repo, snapshot = deployed
    album = next(n for n in snapshot["nodes"] if n["path"] == "trips/norway")
    for name in ("A", "Disabled", "Family", "Rigi & See"):
        snapshot["nodes"].append(
            dict(
                album,
                path="trips/" + name,
                title=name,
                aliases=[],
                enabled=name != "Disabled",
                acl=[["outer"]] if name == "Family" else [],
            )
        )
    repo.commit(snapshot, 1)
    client = app.test_client()
    first = client.get("/trips/A?lang=it").text
    assert 'rel="prev"' not in first
    assert 'rel="next" href="/trips/Rigi%20%26%20See?lang=it"' in first
    assert "Family" not in first and "Disabled" not in first
    assert 'aria-label="Adjacent albums"' in first
    assert 'rel="next"' not in client.get("/trips/norway/fjord.jpg").text
    assert 'rel="prev" href="/trips/Rigi%20%26%20See"' in client.get("/trips/norway").text
    client.get("/?key=" + library[2]["access"]["outer"]["token"])
    assert 'rel="next" href="/trips/Family"' in client.get("/trips/A").text
    next(key for key in snapshot["access"] if key["label"] == "outer")["expires_at"] = 0
    repo.commit(snapshot, 2)
    assert "/trips/Family" not in client.get("/trips/A").text


def test_albums_remember_recent_and_tag_order_across_collections(deployed):
    app, repo, snapshot = deployed
    album = next(n for n in snapshot["nodes"] if n["path"] == "trips/norway")
    photo = next(m for m in snapshot["media"] if m["album"] == album["path"])
    for name, time, tags in [("Alps", 10, ["bike"]), ("Coast", 30, []), ("Lake", 20, ["bike"])]:
        snapshot["nodes"].append(dict(album, path=name, title=name, parent="", aliases=[]))
        snapshot["media"].append(dict(photo, album=name, mtime=time, tags=tags))
    repo.commit(snapshot, 1)
    client = app.test_client()
    assert 'rel="next" href="/Coast"' in client.get("/Alps").text
    assert 'rel="next" href="/Lake?tag=bike"' in client.get("/Alps?tag=bike").text
    assert 'rel="next"' not in client.get("/Lake?tag=bike").text
    assert 'rel="prev" href="/trips/norway?via=recent"' in client.get("/Coast?via=recent").text
    assert 'rel="next" href="/Alps?via=home"' in client.get("/Lake?via=home").text
    assert 'href="/Coast?via=home"' in client.get("/").text
    assert 'href="/Coast?via=recent"' in client.get("/?section=albums").text
    assert 'rel="prev" href="/Coast"' in client.get("/Lake?tag=missing").text
    assert "private/family" not in client.get("/Coast?via=recent").text


@pytest.mark.parametrize("query", ["tag=summer", "via=recent"])
def test_album_order_changes_with_viewer_and_revision(deployed, library, query):
    app, repo, snapshot = deployed
    guest = app.test_client()
    shared = app.test_client()
    target = "/trips/norway?" + query
    for key in library[2]["access"].values():
        shared.get("/", query_string={"key": key["token"]})
    private = next(photo for photo in snapshot["media"] if photo["album"] == "private/family")
    private["tags"] = ["summer"]
    repo.commit(snapshot, 1)
    assert "/private/family?" in shared.get(target).text
    assert "/private/family?" not in guest.get(target).text
    assert "/private/family?" in shared.get(target).text
    next(node for node in snapshot["nodes"] if node["path"] == "private/family")["enabled"] = False
    repo.commit(snapshot, 2)
    assert "/private/family?" not in shared.get(target).text
