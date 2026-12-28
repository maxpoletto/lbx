import json

import pytest
from PIL import Image

from lbx.library import scan
from lbx.sorting import filename_time


@pytest.mark.parametrize(
    "filename, expected",
    [
        ("VID_20220408_223001.mp4", "2022-04-08T22:30:01"),
        ("0001-VID_20141214_190022847.mp4", "2014-12-14T19:00:22"),
        ("PXL_20240229_000009123.TS.mp4", "2024-02-29T00:00:09"),
        ("video-2009-11-07-16-22-40.mov", "2009-11-07T16:22:40"),
        ("2024-04-08 12.32.16.jpg", "2024-04-08T12:32:16"),
        ("IMG_20220101-010203-1.jpg", "2022-01-01T01:02:03"),
        ("20220101T010203.jpg", "2022-01-01T01:02:03"),
        ("20220101010203.jpg", "2022-01-01T01:02:03"),
        ("20230229_010203-20230301_010203.jpg", "2023-03-01T01:02:03"),
        ("DSCF4186.JPG", None),
        ("20240229-hike.jpg", None),
        ("VID_20230229_010203.mov", None),
        ("IMG_20220408_246000.jpg", None),
        ("VID_20220408_12345.mp4", None),
        ("VID_20220408_1234567.mp4", None),
        ("12320220408_123456.jpg", None),
    ],
)
def test_filename_time(filename, expected):
    assert filename_time(filename) == expected


def test_smart_photo_sort_uses_each_filename_across_batches_and_direct_links(deployed, library):
    app, repo, _ = deployed
    root, _, owner = library
    folder = root / "trips/norway"
    # Identical, untagged files share one source. Their names sort in reverse time order.
    names = [f"{60 - i:03d}-IMG_20220408_2230{i:02d}.jpg" for i in range(50)]
    image = Image.new("RGB", (16, 16))
    for name in names:
        image.save(folder / name)
    snapshot, files, _ = scan(root, owner)
    [sha] = repo.plan(snapshot)["missing"]
    with files[sha].open("rb") as stream:
        repo.upload(sha, stream, files[sha].stat().st_size)
    repo.commit(snapshot, 1)
    client = app.test_client()
    url = "/trips/norway"
    batch = client.get(url + "?sort=smart&tiles=1&page=2").json
    assert [photo["filename"] for photo in batch["photos"]] == [*names[48:], "fjord.jpg"]
    direct = client.get(f"{url}/{names[49]}?sort=smart").text
    data = json.loads(direct.split('id="photo-data">')[1].split("</script>")[0])
    assert data["page"] == 2 and data["photos"][1]["filename"] == names[49]
