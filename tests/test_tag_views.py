"""Tag views share one set of visible matches and link to complete albums."""

from html import unescape

from conftest import source_id


def test_tag_albums_include_partial_and_inherited_matches_and_open_full_albums(deployed):
    app, repo, snapshot = deployed
    album = next(n for n in snapshot["nodes"] if n["path"] == "trips/norway")
    photo = next(m for m in snapshot["media"] if m["album"] == album["path"])
    snapshot["media"].append(dict(photo, filename="trail.jpg", tags=[*photo["tags"], "bike"]))
    repo.commit(snapshot, 1)
    client = app.test_client()
    for url in ("/_/search?tag=bike", "/_/search?q=%23bike", "/_/search?tag=bike&view=unknown"):
        page = " ".join(unescape(client.get(url + "&lang=it").text).split())
        assert "<h1>#bike</h1>" in page
        assert 'aria-current="page">Albums <span>1</span>' in page
        assert 'href="/_/search?tag=bike&view=photos&lang=it"' in page
        assert page.count('class="cover album-card"') == 1 and "1 of 2" in page
        assert 'href="/trips/norway?tag=bike&lang=it"' in page
        assert 'id="photo-grid"' not in page and "No photographs" not in page
    album_page = client.get("/trips/norway?lang=it").text
    assert album_page.count("data-photo=") == 2 and "tag-views" not in album_page
    inherited = client.get("/_/search?tag=travel").text
    assert "Photographs <span>2</span>" in inherited
    photos = client.get("/_/search?tag=bike&view=photos").text
    assert photos.count("data-photo=") == 1 and 'class="cover album-card"' not in photos
    assert "trail.jpg" in photos and "fjord.jpg" not in photos


def test_tag_views_check_visibility_and_key_revocation(deployed, library):
    app, repo, snapshot = deployed
    private = next(m for m in snapshot["media"] if m["album"] == "private/family")
    private["tags"] = ["summer"]
    repo.commit(snapshot, 1)
    token = source_id(repo, "secret.jpg")
    client = app.test_client()

    def check(count):
        for view in ("albums", "photos"):
            url = f"/_/search?tag=summer&view={view}"
            page = client.get(url).text
            assert f"Albums <span>{count}</span>" in page
            assert f"Photographs <span>{count}</span>" in page
            assert (token in page) == (count == 2)
            assert ("/private/family" in page) == (count == 2)
            batch = client.get(url + "&tiles=1").json
            assert batch["total"] == count
            html = batch["blocks"]["albums"] if view == "albums" else batch["html"]
            assert (token in html) == (count == 2)

    check(1)
    client.get("/", query_string={"key": [key["token"] for key in library[2]["access"].values()]})
    check(2)
    snapshot["access"][0]["expires_at"] = 0
    repo.commit(snapshot, 2)
    check(1)


def test_tag_album_pagination_preserves_filters_language_and_view(deployed):
    app, repo, snapshot = deployed
    album = next(n for n in snapshot["nodes"] if n["path"] == "trips/norway")
    photo = next(m for m in snapshot["media"] if m["album"] == album["path"])
    for i in range(24):
        path = f"trips/stop-{i:02}"
        snapshot["nodes"].append(dict(album, path=path, title=f"Stop {i}", aliases=[]))
        snapshot["media"].append(dict(photo, album=path))
    repo.commit(snapshot, 1)
    client = app.test_client()
    url = "/_/search?tag=summer&q=mountain&lang=it&view=albums"
    first = unescape(client.get(url).text)
    assert first.count('class="cover album-card"') == 24
    assert "Albums <span>25</span>" in first
    assert "q=mountain&tag=summer&view=albums&page=2&lang=it" in first
    last = unescape(client.get(url + "&page=2").text)
    assert last.count('class="cover album-card"') == 1 and "Stop 23" in last
    assert 'href="/_/search?tag=summer&view=photos&q=mountain&lang=it"' in last
    assert "No matching albums" in client.get("/_/search?tag=summer&q=nonexistent").text


def test_saved_tag_view_does_not_override_explicit_links_or_plain_search(deployed):
    app, _, _ = deployed
    client = app.test_client()
    client.set_cookie("lbx_tag_view", "photos")
    assert "data-photo=" in client.get("/_/search?tag=summer").text
    assert "data-photo=" not in client.get("/_/search?tag=summer&view=albums").text
    client.set_cookie("lbx_tag_view", "albums")
    page = client.get("/_/search?q=norway").text
    assert "tag-views" not in page and "data-photo=" in page and 'class="cover album-card"' in page


def test_tag_arrows_follow_visible_menu_order_and_keep_view_and_language(deployed):
    app, repo, snapshot = deployed
    snapshot["site"]["featured_tags"] = ["travel", "invisible", "summer"]
    repo.commit(snapshot, 1)
    client = app.test_client()
    first = unescape(client.get("/_/search?tag=travel&view=photos&lang=it").text)
    assert 'rel="next" href="/_/search?tag=summer&view=photos&lang=it"' in first
    assert 'rel="prev"' not in first and "invisible" not in first
    last = unescape(client.get("/_/search?tag=summer&view=albums").text)
    assert 'rel="prev" href="/_/search?tag=travel&view=albums"' in last
    assert 'rel="next"' not in last
    assert "Adjacent tags" not in client.get("/_/search?tag=summer&q=foo").text
