import hashlib
import io

import pytest
from PIL import Image

from lbx.images import display_copy, inspect_image, source_key
from lbx.util import LBXError


def sample_master(path):
    exif = Image.Exif()
    exif[274] = 6
    exif[272] = "Mountain camera"
    exif[270] = "Tödi and Gross Düssi."
    exif[0x8769] = {36867: "2025:07:04 12:34:56", 34855: 200, 42036: "Wide",
                   33434: 0.005, 33437: 5.6, 37386: 35.0, 37500: b"private maker notes"}
    exif[0x8825] = {1: "N", 2: (42, 30, 0)}
    Image.new("RGB", (1200, 800), "navy").save(path, exif=exif, comment=b"private comment")


def test_display_copy_normalizes_pixels_and_keeps_only_gallery_exif(tmp_path):
    path = tmp_path / "camera.jpg"
    sample_master(path)
    before = path.read_bytes()
    payload = display_copy(path, 480)
    assert inspect_image(io.BytesIO(payload)) == {
        "width": 320, "height": 480, "camera": "Mountain camera", "lens": "Wide", "taken": "2025-07-04T12:34:56",
        "iso": "200", "aperture": 5.6, "exposure": 0.005, "focal_length": 35.0,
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
