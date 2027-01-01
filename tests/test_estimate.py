import hashlib
import io
import shutil

import pytest
from PIL import Image

from lbx import profiles, video
from lbx.cli import main
from lbx.estimate import cache_estimate, unique_sources
from lbx.images import SIZES, UPLOAD_SPOOL_BYTES, display_copy, encode_variant, source_key, variant, variant_bound
from lbx.library import hash_source, inventory, scan
from lbx.progress import byte_size
from lbx.storage import FilesystemStorage
from lbx.util import read_json, write_json


def test_estimate_help_distinguishes_first_sync_from_pending_uploads(capsys):
    with pytest.raises(SystemExit) as result:
        main(["my-photos", "help", "estimate"])
    assert result.value.code == 0
    help_text = " ".join(capsys.readouterr().out.split())
    assert "empty server" in help_text and "sync --dry-run" in help_text


@pytest.mark.parametrize("mode", ["original", "display"])
def test_unsampled_estimate_shows_capped_bounds_and_prewarming(library, monkeypatch, capsys, mode):
    root, _, _ = library
    manifest = root / "manifest.json"
    write_json(manifest, dict(read_json(manifest), max_size=1500, upload_mode=mode))
    args = ["estimate", str(root), "--sample", "0", "--s3-min-size"]
    assert main([*args, "1500"]) == 0
    report = capsys.readouterr().out
    assert "Server image bounds in pixels: 480, 800 (prewarmed on upload)" in report
    assert "S3 image bounds in pixels: 1500\n" in report
    monkeypatch.setenv("LBX_S3_PREWARM", "0")
    assert main([*args, "1501"]) == 0
    assert "Server image bounds in pixels: 480, 800, 1500 (on demand)" in capsys.readouterr().out


def test_mixed_estimates_share_selection_but_count_albums_by_media_type(library, monkeypatch, capsys):
    root, _, _ = library
    path = root / "manifest.json"
    write_json(path, dict(read_json(path), sync=["photos", "videos"], upload_mode="display"))
    album = root / "trips/norway"
    write_json(root / "private/manifest.json", {"sync": []})
    (album / "fjord.jpg").write_bytes(b"photo")
    (album / "second.jpg").write_bytes(b"photo")
    (album / "movie.mp4").write_bytes(b"footage")
    movies = root / "movies"
    movies.mkdir()
    (movies / "same.mov").write_bytes(b"footage")
    (movies / "skip.jpg").write_bytes(b"filtered")
    write_json(movies / "manifest.json", {"filter": ["exclude:skip*"]})
    (root / "empty").mkdir()

    args = ["estimate", str(root), "--sample", "0", "--no-progress"]
    header = "Selected for sync · 2 photos (10 B) · 2 videos (14 B)\nTotal before deduplication · 24 B (24 bytes)\n\n"
    assert main(args) == 0
    photos = capsys.readouterr().out
    assert photos.startswith(
        header + 'Photo stats (use "estimate --video" for video estimates):\n'
        "2 photographs · 1 album · 1 unique original\n"
    )
    assert "Unique photo originals: 5 B (5 bytes)" in photos
    assert "Duplicate original bytes: 5 B" in photos
    assert "Fresh server" not in photos

    def probe(path, stat):
        return video.Video(path, stat, 10, 1280, 720, "h264", "aac", 24)

    monkeypatch.setattr(video, "probe", probe)
    assert main([*args, "--video"]) == 0
    videos = capsys.readouterr().out
    assert videos.startswith(header + "Video stats:\n2 videos · 2 albums · 1 unique original\n")
    assert "Unique video originals: 7 B (7 bytes)" in videos
    assert "Local inventory" not in videos and "Preview" not in videos


def test_offline_estimate_filters_and_deduplicates_without_writes(library, monkeypatch, capsys):
    root, _, credentials = library
    album = root / "trips/norway"
    original = album / "fjord.jpg"
    second = root / "private/family/secret.jpg"
    shutil.copyfile(original, second.parent / "duplicate.jpg")
    (album / "skip.jpg").write_bytes(b"filtered")
    (album / ".hidden.jpg").write_bytes(b"hidden")
    (album / "notes.txt").write_text("ignored")
    write_json(root / "trips/manifest.json", {"filter": ["exclude:skip*"]})
    cache = profiles.cache_path(root)

    def unexpected(*args, **kwargs):
        pytest.fail("Unexpected server request, image decode or hashing of a cached photo")

    monkeypatch.setattr("lbx.cli.Client.request", unexpected)
    monkeypatch.setattr("lbx.estimate.open_source", unexpected)
    total = original.stat().st_size + second.stat().st_size
    args = ["estimate", str(root), "--sample", "0", "--no-progress"]
    assert main(args) == 0
    result = capsys.readouterr()
    assert "\n\nPhoto stats:\n3 photographs · 2 albums · 2 unique originals\n" in result.out
    assert "estimate --video" not in result.out
    assert "Estimated space for first sync to an empty server" in result.out
    assert f"Unique photo originals: {byte_size(total)} ({total:,} bytes)" in result.out
    assert f"Space saved by deduplication: {byte_size(original.stat().st_size)}" in result.out
    assert "cache excluded" in result.out
    assert "notes.txt" in result.err and "Inventory" not in result.err
    assert not cache.exists()

    scan(root, credentials)
    before = cache.read_bytes()
    monkeypatch.setattr("lbx.estimate.hash_source", unexpected)
    assert main(args) == 0
    assert capsys.readouterr() == result
    assert cache.read_bytes() == before


@pytest.mark.parametrize("damage", ["truncated", "wrong-root", "missing-hash", "bad-hash", "bad-caption"])
def test_estimate_ignores_bad_cache_data_and_sync_repairs_it(library, damage):
    root, _, credentials = library
    album = root / "trips/norway"
    shutil.copyfile(album / "fjord.jpg", album / "copy.jpg")
    expected, _, _ = scan(root, credentials)
    tree = inventory(root, credentials)
    entries = read_json(tree.cache_path)
    if damage == "truncated":
        tree.cache_path.write_text("{")
    elif damage == "wrong-root":
        write_json(tree.cache_path, [])
    else:
        entry = entries["trips/norway/copy.jpg"]
        if damage == "missing-hash":
            del entry["hash"]
        elif damage == "bad-hash":
            entry["hash"] = "bad"
        else:
            entry["embedded_caption"] = 42
        write_json(tree.cache_path, entries)
    damaged = tree.cache_path.read_bytes()
    assert len(unique_sources(tree, lambda event: None)) == 2
    assert tree.cache_path.read_bytes() == damaged
    assert scan(root, credentials)[0] == expected
    assert len(tree.cached_photos()) == 3


def test_only_hash_equal_sizes_and_keep_different_content(library, monkeypatch):
    root, _, credentials = library
    paths = [root / "trips/norway/fjord.jpg", root / "private/family/secret.jpg"]
    paths[0].write_bytes(b"same length")
    paths[1].write_bytes(b"diff length")
    other = paths[0].parent / "other.jpg"
    other.write_bytes(b"unique size, no need to read")
    hashed = []

    def record(path, stamp):
        hashed.append(path)
        return hash_source(path, stamp)

    monkeypatch.setattr("lbx.estimate.hash_source", record)
    events = []
    sources = unique_sources(inventory(root, credentials), events.append)
    assert set(hashed) == set(paths)
    assert {path for path, _ in sources} == {*paths, other}
    assert events[-1].finished and events[-1].bytes_done == 22


@pytest.mark.parametrize("cap,expected_bounds", [(0, 5), (2400, 4), (600, 2), (100, 1)])
def test_sample_matches_actual_distinct_cached_objects(library, tmp_path, cap, expected_bounds):
    root, _, credentials = library
    # Include transparency, and a source smaller than most bounds.
    Image.new("RGBA", (700, 300), (20, 180, 10, 128)).save(root / "trips/norway/lake.png")
    tree = inventory(root, credentials)
    events = []
    sources = unique_sources(tree, events.append)
    bounds = sorted({variant_bound(size, cap) for size in SIZES})
    assert len(bounds) == expected_bounds
    estimates = cache_estimate(sources, bounds, 16, events.append, formats=("jpeg", "webp"))
    assert events[-1].finished and events[-1].completed == len(sources)
    store = FilesystemStorage(tmp_path / "objects")
    for path, _ in sources:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        with path.open("rb") as stream:
            store.put(source_key(digest), stream)
        for size in SIZES:
            for fmt in ("webp", "jpeg"):
                variant(store, digest, size=size, fmt=fmt, cap=cap)
    for fmt in ("webp", "jpeg"):
        objects = list(store.root.rglob(f"*.{fmt}"))
        assert len(objects) == len(sources) * expected_bounds
        assert estimates[fmt] == sum(obj.stat().st_size for obj in objects)


def test_cache_sample_counts_a_shared_photo_once(library, capsys):
    root, _, _ = library
    shutil.copyfile(root / "trips/norway/fjord.jpg", root / "private/family/secret.jpg")
    assert main(["estimate", str(root)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert "2 photographs · 2 albums · 1 unique original" in lines
    assert "On-demand cache · sampled 1 of 1 original" in lines


def test_sample_limit_and_weighted_estimate(library, monkeypatch, capsys):
    root, _, _ = library
    album = root / "trips/norway"
    for i in range(3):
        (album / f"{i}.jpg").write_bytes((album / "fjord.jpg").read_bytes() + bytes(i + 1))
    path = root / "manifest.json"
    write_json(path, {**read_json(path), "max_size": 128, "cache_formats": ["webp", "jpeg"]})
    encoded = []

    def record(image, fmt):
        assert max(image.size) == 128
        output = encode_variant(image, fmt)
        encoded.append((fmt, output.getbuffer().nbytes))
        return output

    monkeypatch.setattr("lbx.estimate.encode_variant", record)
    assert main(["estimate", str(root), "--sample", "2"]) == 0
    assert [fmt for fmt, _ in encoded] == ["webp", "jpeg"] * 2
    report = capsys.readouterr().out
    for fmt, label in [("webp", "WebP"), ("jpeg", "JPEG")]:
        first, second = [size for name, size in encoded if name == fmt]
        assert f"Additional {label} cache: ~{byte_size(2 * first + 3 * second)}" in report
    assert "sampled 2 of 5" in report and "Image bounds in pixels: 128" in report
    assert "Suggested capacity" in report
    assert not profiles.cache_path(root).exists()


def test_display_estimate_counts_only_smaller_jpegs(tmp_path):
    store = FilesystemStorage(tmp_path / "objects")
    sources = []
    for width in (600, 2600):
        path = tmp_path / f"{width}.jpg"
        Image.new("RGB", (width, 900 if width > 600 else 400)).save(path)
        sources.append((path, path.stat()))
        upload = display_copy(path, 2400)
        sha = hashlib.sha256(upload).hexdigest()
        store.put(source_key(sha), io.BytesIO(upload))
        for size in SIZES:
            variant(store, sha, size=size, fmt="jpeg", cap=2400, display_edge=min(width, 2400))
    cached = list(store.root.rglob("*.jpeg"))
    assert sorted(int(path.stem) for path in cached) == [480, 480, 800, 1600]
    estimates = cache_estimate(sources, [480, 800, 1600, 2400], 2, lambda event: None, display_size=2400)
    assert estimates["jpeg"] == sum(path.stat().st_size for path in cached)


def test_display_estimate_measures_reencoded_sources_and_their_cache(library, tmp_path, capsys):
    root, _, credentials = library
    manifest = root / "manifest.json"
    write_json(manifest, dict(read_json(manifest), upload_mode="display", max_size=240, cache_formats=["jpeg", "webp"]))
    store = FilesystemStorage(tmp_path / "objects")
    sources = unique_sources(inventory(root, credentials), lambda event: None)
    data = [display_copy(path, 240) for path, _ in sources]
    for payload in data:
        sha = hashlib.sha256(payload).hexdigest()
        store.put(source_key(sha), io.BytesIO(payload))
        for fmt in ("jpeg", "webp"):
            variant(store, sha, size="large", cap=240, fmt=fmt, display_edge=240)

    assert not list(store.root.rglob("*.jpeg"))
    assert list(store.root.rglob("*.webp"))
    args = ["estimate", str(root)]
    assert main(args) == 0
    report = capsys.readouterr().out
    assert "Unique photo originals:" in report and "Originals to store" not in report
    assert f"Estimated display JPEGs to store: {byte_size(sum(map(len, data)))}" in report
    for fmt, label in [("webp", "WebP"), ("jpeg", "JPEG")]:
        size = sum(obj.stat().st_size for obj in store.root.rglob(f"*.{fmt}"))
        assert f"Additional {label} cache: ~{byte_size(size)}" in report
    assert main([*args, "--sample", "0"]) == 0
    assert "requires sampling" in capsys.readouterr().out


def test_empty_library_scratch_and_bad_sample(library, capsys):
    root, _, _ = library
    shutil.rmtree(root / "trips")
    shutil.rmtree(root / "private")
    args = ["estimate", str(root)]
    assert main(args) == 0
    assert "0 photographs · 0 albums · 0 unique originals" in capsys.readouterr().out
    album = root / "album"
    album.mkdir()
    bad = album / "bad.jpg"
    with bad.open("wb") as stream:
        stream.truncate(UPLOAD_SPOOL_BYTES + 1024 * 1024)
    assert main(args) == 1
    result = capsys.readouterr()
    assert "Temporary upload space: 9.0 MiB" in result.out
    assert str(bad) in result.err
    assert main([*args, "--sample", "-1"]) == 1
    assert "--sample" in capsys.readouterr().err
