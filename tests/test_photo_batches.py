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
def test_continuous_scrolling_in_chromium(many_photos):
    script = Path(__file__).parents[1] / "tools/browser-scroll.cjs"
    with make_server("127.0.0.1", 0, many_photos, threaded=True) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            subprocess.run(["node", script, f"http://127.0.0.1:{server.server_port}"], check=True, timeout=60)
        finally:
            server.shutdown()
            thread.join()
