"""Check incremental viewing against the same server routes as ordinary pages."""

import json
import os
import subprocess
from pathlib import Path
from threading import Thread

import pytest
from werkzeug.serving import make_server


@pytest.fixture
def many_photos(deployed):
    app, repo, snapshot = deployed
    source = next(item for item in snapshot["media"] if item["filename"] == "fjord.jpg")
    snapshot["media"] = [
        dict(source, filename=f"image-{number:03d}.jpg", caption={"en": f"Photo {number}", "it": f"Foto {number}"})
        for number in range(1, 106)
    ]
    for node in snapshot["nodes"]:
        node["grid"].update(thumbnail_shape="square", show_photo_numbers=False)
    repo.commit(snapshot, 1, prune=True)
    return app


@pytest.fixture
def many_cards(many_photos, deployed):
    app, repo, snapshot = deployed
    folder = next(n for n in snapshot["nodes"] if n["path"] == "trips")
    album = next(n for n in snapshot["nodes"] if n["path"] == "trips/norway")
    for i in range(25):
        path = f"trips/side-{i:02}"
        snapshot["nodes"].append(dict(folder, path=path, parent="trips", title=f"Side {i}"))
        snapshot["nodes"].append(dict(album, path=path + "/stop", parent=path, aliases=[]))
    for i in range(51):
        path = f"trips/ride-{i:02}"
        title = {"en": f"Ride {i}", "it": f"Giro {i}"}
        snapshot["nodes"].append(dict(album, path=path, title=title, aliases=[]))
        for name, tags in (("a.jpg", ["bike"]), ("b.jpg", [])):
            snapshot["media"].append(dict(snapshot["media"][0], album=path, filename=name, title=title, tags=tags))
    repo.commit(snapshot, 2)
    return app


def test_folder_batches_cross_from_collections_to_albums(many_cards):
    client = many_cards.test_client()
    initial = client.get("/trips?lang=it").text
    assert 'data-total="77"' in initial and 'data-pages="4"' in initial
    assert initial.count('class="cover folder-card"') == 24 and 'class="cover album-card"' not in initial
    assert 'id="collections-title">Collections <span>25' in initial
    assert 'id="albums-title">Albums <span>52' in initial
    batch = client.get("/trips?lang=it&page=2&tiles=1").json
    assert (batch["total"], batch["page"], batch["revision"]) == (77, 2, 3)
    assert batch["blocks"]["collections"].count("folder-card") == 1
    assert batch["blocks"]["albums"].count("album-card") == 23
    assert 'href="/trips/ride-00?lang=it"' in batch["blocks"]["albums"]
    assert "Giro 0" in batch["blocks"]["albums"]
    end = client.get("/trips?page=4&tiles=1").json
    assert list(end["blocks"]) == ["albums"] and end["blocks"]["albums"].count("album-card") == 5


def test_tag_card_batches_keep_the_match_count_and_locale(many_cards):
    client = many_cards.test_client()
    url = "/_/search?tag=bike&view=albums&lang=it"
    initial = client.get(url).text
    assert 'data-total="51"' in initial and initial.count('class="cover album-card"') == 24
    assert "page=2" in initial
    response = client.get(url + "&page=3&tiles=1")
    assert "no-store" in response.headers["Cache-Control"]
    batch = response.json
    assert batch["total"] == 51 and "photos" not in batch
    cards = batch["blocks"]["albums"]
    assert cards.count("album-card") == 3 and "Giro 50" in cards and "1 of 2" in " ".join(cards.split())
    assert 'href="/trips/ride-50?tag=bike&amp;lang=it"' in cards
    album = client.get("/trips/ride-24?tag=bike&lang=it").text
    assert 'rel="prev" href="/trips/ride-23?tag=bike&amp;lang=it"' in album
    assert 'data-up="/_/search?tag=bike&amp;view=albums&amp;page=2&amp;lang=it"' in album
    assert 'rel="prev"' not in client.get("/trips/ride-00?tag=bike").text
    assert 'rel="prev" href="/trips/norway"' in client.get("/trips/ride-00").text


@pytest.mark.parametrize(
    "url,first",
    [
        ("/trips/norway?sort=name", 1),
        ("/trips/norway?sort=name:rev", 105),
        ("/_/search?tag=summer&view=photos", 1),
        ("/_/search?q=mountain", 1),
    ],
)
def test_batches_follow_grid_sort_language_and_fallback_links(many_photos, url, first):
    client = many_photos.test_client()
    url += "&lang=it"
    initial = client.get(url).get_data(as_text=True)
    data = json.loads(initial.split('id="photo-data">')[1].split("</script>")[0])
    assert data["total"] == 105 and data["pages"] == 3
    assert len(data["photos"]) == initial.count("data-photo=") == 48
    assert "page=2" in initial and 'class="pagination"' in initial
    photos = data["photos"].copy()
    for page, count in [(2, 48), (3, 9)]:
        response = client.get(f"{url}&page={page}&tiles=1")
        assert "no-store" in response.headers["Cache-Control"]
        batch = response.json
        assert batch["page"] == page and batch["revision"] == data["revision"]
        assert batch["total"] == data["total"]
        assert batch["html"].count("data-photo=") == len(batch["photos"]) == count
        assert 'id="photo-data"' not in batch["html"] and "photo-index" not in batch["html"]
        assert f'data-photo="{len(photos)}"' in batch["html"]
        assert f'photo-text">{batch["photos"][0]["caption"]}</span>' in batch["html"]
        assert batch["photos"][0]["caption"].startswith("Foto ")
        fallback = client.get(f"{url}&page={page}").get_data(as_text=True)
        assert batch["photos"][0]["filename"] in fallback
        photos.extend(batch["photos"])
    assert [photo["number"] for photo in photos] == list(range(1, 106))
    numbers = range(1, 106) if first == 1 else range(105, 0, -1)
    assert [photo["filename"] for photo in photos] == [f"image-{i:03d}.jpg" for i in numbers]


def test_batch_requests_recheck_access(deployed, library):
    app, repo, snapshot = deployed
    keys = library[2]["access"]
    client = app.test_client()
    url = "/private/family?tiles=1"
    search = "/_/search?q=secret&tiles=1"
    assert client.get(url).status_code == 403
    assert not client.get(search).json["photos"]
    client.get("/", query_string={"key": [item["token"] for item in keys.values()]})
    assert client.get(url).json["total"] == client.get(search).json["total"] == 1
    snapshot["access"][0]["expires_at"] = 0
    repo.commit(snapshot, 1)
    assert client.get(url).status_code == 403
    assert not client.get(search).json["photos"]


@pytest.mark.skipif(not os.getenv("LBX_BROWSER_TESTS"), reason="Optional Playwright test")
def test_continuous_scrolling_in_chromium(many_cards):
    script = Path(__file__).parents[1] / "tools/browser-scroll.cjs"
    with make_server("127.0.0.1", 0, many_cards, threaded=True) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            subprocess.run(["node", script, f"http://127.0.0.1:{server.server_port}"], check=True, timeout=60)
        finally:
            server.shutdown()
            thread.join()
