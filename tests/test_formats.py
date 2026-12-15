import io

import pytest
from PIL import Image

from conftest import connect_to_test_server, source_id
from lbx.cli import main
from lbx.images import encode_variant
from lbx.library import scan
from lbx.util import LBXError, read_json, write_json


def configure(root, **settings):
    path = root / "manifest.json"
    write_json(path, {**read_json(path), **settings})


@pytest.mark.parametrize("invalid", [[], "jpeg", ["png"], ["jpeg", "jpeg"], [None]])
def test_cache_formats_checked_on_both_sides(deployed, library, invalid):
    root, _, owner = library
    _, repo, snapshot = deployed
    configure(root, cache_formats=invalid)
    with pytest.raises(LBXError, match="cache_formats"):
        scan(root, owner)
    snapshot["site"]["cache_formats"] = invalid
    with pytest.raises(LBXError, match="cache_formats"):
        repo.plan(snapshot)


def test_cache_formats_are_root_only(library):
    root, _, owner = library
    configure(root / "trips/norway", cache_formats=["webp"])
    with pytest.raises(LBXError, match="root manifest"):
        scan(root, owner)


def test_default_cache_and_changing_formats_without_reupload(deployed, library, monkeypatch):
    app, repo, _ = deployed
    root, _, _ = library
    client = app.test_client()
    calls = connect_to_test_server(monkeypatch, app)
    url = "/_/m/" + source_id(repo, "fjord.jpg")
    cache = repo.storage.root / "variants"
    browser = {"Accept": "image/avif,image/webp,*/*;q=0.8"}

    def check_image(fmt, query="", headers=None):
        response = client.get(url + query, headers=headers)
        assert response.status_code == 200
        assert response.mimetype == "image/" + fmt
        assert "Accept" in response.vary
        with Image.open(io.BytesIO(response.data)) as image:
            assert image.format.lower() == fmt

    check_image("jpeg", headers=browser)
    assert client.get(url + "?fmt=webp").status_code == 406
    assert client.get(url, headers={"Accept": "image/webp"}).status_code == 406
    assert not list(cache.rglob("*.webp"))

    configure(root, cache_formats=["jpeg", "webp"])
    assert main(["sync", str(root)]) == 0
    check_image("webp", headers=browser)
    check_image("jpeg", headers={"Accept": "*/*"})
    check_image("jpeg", "?fmt=jpeg", browser)
    check_image("webp", "?fmt=webp")
    assert len(list(cache.rglob("*.webp"))) == 1

    configure(root, cache_formats=["webp"])
    assert main(["sync", str(root)]) == 0
    check_image("webp")
    check_image("webp", "?download=1")
    assert client.get(url + "?fmt=jpeg").status_code == 406
    assert len(list(cache.rglob("*.jpeg"))) == 1  # Old cache remains on disk.
    assert not any(call.startswith("sources/") for call in calls)


@pytest.mark.parametrize("fmt", ["jpeg", "webp"])
def test_single_format_estimate_encodes_only_selected_output(library, fmt, monkeypatch, capsys):
    root, _, _ = library
    if fmt == "webp":
        configure(root, cache_formats=["webp"], upload_mode="display")

    calls = []

    def encode(image, name):
        calls.append(name)
        return encode_variant(image, name)

    monkeypatch.setattr("lbx.estimate.encode_variant", encode)
    assert main(["estimate", str(root), "--sample", "1"]) == 0
    assert calls == [fmt] * 4
    report = capsys.readouterr().out
    assert ("Additional JPEG cache" in report) == (fmt == "jpeg")
    assert ("Additional WebP cache" in report) == (fmt == "webp")
