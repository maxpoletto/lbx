import hashlib
import io
import json
import shutil

import pytest
from PIL import Image

from conftest import connect_to_test_server
from lbx import profiles
from lbx.cli import Client, main
from lbx.images import display_copy, display_upload, inspect_image, resize_variant, source_key, variant
from lbx.library import scan
from lbx.storage import FilesystemStorage
from lbx.util import LBXError, read_json, write_json
from lbx.web import create_app


def sample_master(path):
    exif = Image.Exif()
    exif[274] = 6
    exif[272] = "Mountain camera"
    exif[270] = "Tödi and Gross Düssi."
    exif[0x8769] = {
        36867: "2025:07:04 12:34:56",
        34855: 200,
        42036: "Wide",
        33434: 0.005,
        33437: 5.6,
        37386: 35.0,
        37500: b"private maker notes",
    }
    exif[0x8825] = {1: "N", 2: (42, 30, 0)}
    Image.new("RGB", (1200, 800), "navy").save(path, exif=exif, comment=b"private comment")


def test_display_copy_normalizes_pixels_and_keeps_only_gallery_exif(tmp_path):
    path = tmp_path / "camera.jpg"
    sample_master(path)
    before = path.read_bytes()
    payload = display_copy(path, 480)
    assert inspect_image(io.BytesIO(payload)) == {
        "width": 320,
        "height": 480,
        "camera": "Mountain camera",
        "lens": "Wide",
        "taken": "2025-07-04T12:34:56",
        "iso": "200",
        "aperture": 5.6,
        "exposure": 0.005,
        "focal_length": 35.0,
    }
    with Image.open(io.BytesIO(payload)) as im:
        assert im.format == "JPEG"
        assert not {274, 270, 0x8825, 37500} & im.getexif().keys()
    assert b"private" not in payload
    assert path.read_bytes() == before
    # Smaller photos still receive a fresh encode, with no upscaling.
    small = display_copy(path, 2400)
    assert small != before
    assert inspect_image(io.BytesIO(small))["height"] == 1200


@pytest.mark.parametrize("mode,orientation", [("RGB", 1), ("RGB", 6), ("RGBA", 8), ("L", 3)])
def test_single_size_resize_matches_reusable_estimate(mode, orientation):
    with Image.new(mode, (110, 80)) as original:
        original.paste("white", (0, 0, 25, 50))
        original.getexif()[274] = orientation
        with resize_variant(original, 60) as expected:
            assert original.size == (110, 80)
            with resize_variant(original, 60, in_place=True) as actual:
                assert actual.size == expected.size
                assert actual.tobytes() == expected.tobytes()


def test_oversized_image_rejected_before_decoding(monkeypatch):
    image = io.BytesIO()
    Image.new("RGB", (12, 10)).save(image, "JPEG")
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)
    with pytest.raises(LBXError, match="exceeds limit"):
        inspect_image(image)


def test_display_mapping_survives_retry_and_respects_the_bound(deployed, library):
    _, repo, snapshot = deployed
    snapshot["site"].update(upload_mode="display", max_size=300)
    masters = {m["source_hash"] for m in snapshot["media"]}
    assert set(repo.plan(snapshot)["missing"]) == masters
    with pytest.raises(LBXError, match="incomplete"):
        repo.commit(snapshot, 1)
    copies = set()
    for item in snapshot["media"]:
        data = display_copy(library[0] / item["album"] / item["filename"], 300)
        sha = hashlib.sha256(data).hexdigest()
        master = item["source_hash"]
        copies.add(sha)
        with pytest.raises(LBXError, match="max_size"):
            repo.upload(sha, io.BytesIO(data), len(data), master_hash=master, display_size=299)
        assert not repo.storage.exists(source_key(sha))
        repo.upload(sha, io.BytesIO(data), len(data), master_hash=master, display_size=300)
        assert master not in repo.plan(snapshot)["missing"]
    repo.commit(snapshot, 1)
    assert repo.plan(snapshot)["unchanged"]
    with repo.connect() as db:
        assert {r[0] for r in db.execute("SELECT source_hash FROM media")} == copies
    assert {m["source_hash"] for m in snapshot["media"]} == masters
    snapshot["site"]["max_size"] = 400
    assert set(repo.plan(snapshot)["missing"]) == masters
    snapshot["site"]["upload_mode"] = "original"
    assert not repo.plan(snapshot)["missing"]
    assert all(repo.storage.exists(source_key(h)) for h in masters)


@pytest.mark.parametrize("mode,cap", [("unknown", 100), ("display", 0), (None, 128)])
def test_server_rejects_invalid_upload_policy(deployed, mode, cap):
    _, repo, snapshot = deployed
    snapshot["site"].update(upload_mode=mode, max_size=cap)
    with pytest.raises(LBXError, match="upload_mode|max_size"):
        repo.plan(snapshot)


def set_mode(root, bound=300, mode="display"):
    path = root / "manifest.json"
    write_json(path, {**read_json(path), "upload_mode": mode, "max_size": bound})


def test_client_display_sync_and_retry(library, tmp_path, monkeypatch, capsys):
    root, _, credentials = library
    set_mode(root)
    album = root / "trips/norway"
    path = album / "mountain.jpg"
    sample_master(path)
    before = path.read_bytes()
    shutil.copyfile(path, album / "duplicate.jpg")
    app = create_app(tmp_path / "server", api_key=credentials["api_key"])
    repo = app.extensions["lbx"]
    client = app.test_client()
    uploads = []

    def uploaded(raw):
        assert raw != before
        with Image.open(io.BytesIO(raw)) as image:
            assert image.format == "JPEG" and max(image.size) <= read_json(root / "manifest.json")["max_size"]
        uploads.append(raw)

    connect_to_test_server(monkeypatch, app, after_upload=uploaded)
    sync = ["sync", str(root), "--no-progress"]
    assert main([*sync, "--dry-run"]) == 0
    preview = capsys.readouterr().out
    assert "Display JPEGs to upload" in preview and uploads == []
    assert not any(profiles.directory().glob("*/hash-cache.json"))
    assert repo.state()["revision"] == 0
    assert main(sync) == 0
    assert len(uploads) == 3
    assert f"({sum(map(len, uploads)):,} bytes)" in preview
    assert path.read_bytes() == before
    with repo.connect() as db:
        record = db.execute(
            "SELECT m.caption,s.* FROM media m JOIN sources s ON s.hash=m.source_hash WHERE m.filename='mountain.jpg'"
        ).fetchone()
    metadata = json.loads(record["metadata"])
    assert metadata["width"] == 200 and metadata["height"] == 300
    assert metadata["camera"] == "Mountain camera"
    assert "Gross" in json.loads(record["caption"])
    assert not repo.storage.exists(source_key(hashlib.sha256(before).hexdigest()))
    assert b"mountain.jpg" in client.get("/_/search?q=mountain").data
    with monkeypatch.context() as mp:
        mp.setattr("lbx.images.encode_variant", lambda *_: pytest.fail("Re-encoded the display JPEG"))
        response = client.get(f"/_/m/{record['public_id']}?size=original&download=1")
        assert client.get(f"/_/m/{record['public_id']}?size=large").data == response.data
    assert not list(repo.storage.root.rglob("*.jpeg"))
    with Image.open(io.BytesIO(response.data)) as image:
        assert image.size == (200, 300) and not image.getexif()
    assert main(["status", str(root)]) == 0
    assert '"upload_mode": "display"' in capsys.readouterr().out

    # A warm sync, even after a rename, doesn't render or transmit the JPEG again.
    with monkeypatch.context() as mp:
        mp.setattr("lbx.conversion.display_upload", lambda *_: pytest.fail("Re-encoded a known source"))
        assert main(sync) == 0
        assert repo.state()["revision"] == 1
        path.rename(album / "renamed.jpg")
        assert main([*sync, "--prune"]) == 0
        assert len(uploads) == 3
    set_mode(root, 900)
    assert main(sync) == 0
    assert len(uploads) == 6
    assert max(inspect_image(io.BytesIO(data))["height"] for data in uploads[3:]) == 900
    set_mode(root, 300)
    assert main(sync) == 0
    assert len(uploads) == 6


@pytest.mark.parametrize("progressive,orientation", [(False, 1), (True, 1), (False, 6)])
def test_display_jpeg_reuse_strips_metadata_and_handles_other_encodings(tmp_path, progressive, orientation):
    store = FilesystemStorage(tmp_path)
    exif = Image.Exif()
    exif[274] = orientation
    exif[272] = "Sensitive camera"
    raw = io.BytesIO()
    image = Image.effect_noise((640, 480), 90).convert("RGB")
    image.save(raw, "JPEG", exif=exif, progressive=progressive, comment=b"Sensitive comment")
    data = raw.getvalue() + b"Sensitive trailer"
    store.put(source_key("abc"), io.BytesIO(data))

    result = variant(store, "abc", size="small", fmt="jpeg", cap=2400, display_edge=640)
    assert b"Sensitive" not in result
    with Image.open(io.BytesIO(result)) as rendered, Image.open(io.BytesIO(data)) as source:
        assert not rendered.getexif()
        assert rendered.size == ((640, 480) if orientation == 1 else (480, 640))
        if not progressive and orientation == 1:
            assert rendered.tobytes() == source.tobytes()
    assert not (store.root / "variants").exists()
    thumb = variant(store, "abc", size="thumb", fmt="jpeg", cap=2400, display_edge=640)
    assert len(list(store.root.rglob("*.jpeg"))) == 1
    assert b"Sensitive" not in thumb
    with Image.open(io.BytesIO(thumb)) as rendered:
        assert max(rendered.size) == 480


def test_display_mode_fails_closed_on_an_older_server(library, monkeypatch, capsys):
    root, _, _ = library
    set_mode(root)

    def request(self, method, endpoint, value=None, *, raw=None):
        assert endpoint == "sync/negotiate"
        return {"missing": []}

    monkeypatch.setattr(Client, "request", request)
    assert main(["sync", str(root)]) == 1
    assert "does not support display" in capsys.readouterr().err


def test_display_policy_is_root_only_and_requires_a_cap(library):
    root, _, credentials = library
    set_mode(root, 0)
    with pytest.raises(LBXError, match="positive max_size"):
        scan(root, credentials)
    set_mode(root, 2400, "typo")
    with pytest.raises(LBXError, match="upload_mode"):
        scan(root, credentials)
    set_mode(root, 2400)
    write_json(root / "trips/manifest.json", {"upload_mode": "original"})
    with pytest.raises(LBXError, match="root manifest"):
        scan(root, credentials)


def test_master_change_cannot_poison_the_mapping(library):
    root, _, _ = library
    with pytest.raises(LBXError, match="changed after scanning"):
        display_upload(root / "trips/norway/fjord.jpg", "0" * 64, 480)


def test_master_changed_while_converting_is_rejected(library, monkeypatch):
    path = library[0] / "trips/norway/fjord.jpg"
    digest = hashlib.sha256(path.read_bytes()).hexdigest()

    def change_master(stream, size):
        payload = display_copy(stream, size)
        path.write_bytes(b"new file")
        return payload

    monkeypatch.setattr("lbx.images.display_copy", change_master)
    with pytest.raises(LBXError, match="changed during conversion"):
        display_upload(path, digest, 480)


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP", "TIFF"])
def test_supported_inputs_survive_missing_or_invalid_exif_dates(fmt):
    photo = io.BytesIO()
    exif = Image.Exif()
    exif[306] = "not a date"
    Image.new("RGB", (80, 60)).save(photo, fmt, exif=exif)
    assert inspect_image(photo) == {"width": 80, "height": 60, "taken": None}


def test_format_rejections_explain_the_specific_limitation():
    image = Image.new("RGB", (80, 60))
    unsupported = io.BytesIO()
    image.save(unsupported, "GIF")
    with pytest.raises(LBXError, match="^Supported formats"):
        inspect_image(unsupported)
    multipage = io.BytesIO()
    image.save(multipage, "TIFF", save_all=True, append_images=[image])
    with pytest.raises(LBXError, match="^Animated and multi-page"):
        inspect_image(multipage)
