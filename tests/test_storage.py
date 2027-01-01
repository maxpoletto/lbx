import hashlib
import io
import stat

import pytest
from PIL import Image

from conftest import connect_to_test_server, source_id
from lbx.cli import main
from lbx.images import SIZES, source_key, variant
from lbx.progress import byte_size
from lbx.storage import FilesystemStorage, S3Storage, storage_from_environment
from lbx.util import LBXError, read_json, write_json
from lbx.web import create_app


def test_interrupted_json_write_preserves_contents_and_permissions(tmp_path):
    path = tmp_path / "owner.json"
    write_json(path, {"name": "Schärhorn"}, private=True)
    with pytest.raises(TypeError):
        write_json(path, {"name": "partial write", "bad": object()})
    assert list(tmp_path.iterdir()) == [path]
    assert read_json(path) == {"name": "Schärhorn"}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    write_json(path, {}, mode=0o640)
    assert stat.S_IMODE(path.stat().st_mode) == 0o640


def test_filesystem_atomic_replace_and_containment(tmp_path):
    storage = FilesystemStorage(tmp_path)
    storage.put("sources/ab/hash", io.BytesIO(b"complete"))
    with storage.open("sources/ab/hash") as source:
        assert source.read() == b"complete"

    class BrokenStream:
        def read(self, amount):
            raise OSError("connection lost")

    with pytest.raises(OSError):
        storage.put("sources/ab/hash", BrokenStream())
    with storage.open("sources/ab/hash") as source:
        assert source.read() == b"complete"
    assert list((tmp_path / "sources/ab").iterdir()) == [tmp_path / "sources/ab/hash"]
    with pytest.raises(ValueError):
        storage.open("../../outside")


@pytest.fixture
def s3(monkeypatch):
    boto3 = pytest.importorskip("boto3")
    from botocore.exceptions import ClientError

    objects = {}
    calls = []

    class FakeS3:
        def head_object(self, *, Bucket, Key):
            calls.append("HEAD")
            if (Bucket, Key) not in objects:
                raise ClientError({"Error": {"Code": "404"}}, "HeadObject")

        def get_paginator(self, operation):
            assert operation == "list_objects_v2"
            return self

        def paginate(self, *, Bucket, Prefix):
            assert Prefix == "archive/sources/"
            keys = [key for bucket, key in objects if bucket == Bucket and key.startswith(Prefix)]
            for i in range(0, len(keys), 50):
                calls.append("LIST")
                yield {"Contents": [{"Key": key} for key in keys[i : i + 50]]}

        def get_object(self, *, Bucket, Key):
            calls.append("GET")
            if (Bucket, Key) not in objects:
                raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
            return {"Body": io.BytesIO(objects[(Bucket, Key)])}

        def upload_fileobj(self, stream, bucket, key):
            calls.append("PUT")
            objects[(bucket, key)] = stream.read()
            stream.close()

    monkeypatch.setattr(boto3, "client", lambda *args, **kwargs: FakeS3())
    storage = S3Storage("private-bucket", prefix="archive")
    return storage, objects, calls


def test_s3_uses_identical_portable_keys(s3):
    storage, objects, _ = s3
    assert not storage.exists("sources/ab/hash")
    storage.put("sources/ab/hash", io.BytesIO(b"photo"))
    assert storage.exists("sources/ab/hash")
    with storage.open("sources/ab/hash") as source:
        assert source.read() == b"photo"
    assert ("private-bucket", "archive/sources/ab/hash") in objects


def test_s3_variant_uses_one_get_for_a_cache_hit_and_no_reread_after_upload(s3):
    storage, _, calls = s3
    source = io.BytesIO()
    Image.new("RGB", (100, 80)).save(source, "JPEG")
    source.seek(0)
    storage.put(source_key("abc"), source)
    calls.clear()
    fresh = variant(storage, "abc", size="small", fmt="jpeg", cap=50)
    assert calls == ["GET", "GET", "PUT"]
    with Image.open(io.BytesIO(fresh)) as image:
        assert image.size == (50, 40)
    calls.clear()
    assert variant(storage, "abc", size="small", fmt="jpeg", cap=50) == fresh
    assert calls == ["GET"]


def test_storage_access_errors_do_not_trigger_regeneration(s3, monkeypatch):
    from botocore.exceptions import ClientError

    storage, _, calls = s3

    def denied(**kwargs):
        raise ClientError({"Error": {"Code": "AccessDenied"}}, "GetObject")

    monkeypatch.setattr(storage.client, "get_object", denied)
    with pytest.raises(ClientError, match="AccessDenied"):
        variant(storage, "abc", size="small", fmt="jpeg", cap=50)
    assert not calls


def test_plan_lists_large_source_sets_by_prefix_and_detects_lost_objects(s3, library, tmp_path):
    from conftest import photo
    from lbx.db import Repository
    from lbx.library import scan

    root, _, owner = library
    for index in range(120):
        photo(root / "album" / f"{index}.jpg", (index % 12 * 20, index // 12 * 20, 40))
    storage, objects, calls = s3
    repo = Repository(tmp_path / "data", storage)
    snapshot, files, _ = scan(root, owner)
    assert set(repo.plan(snapshot)["missing"]) == files.keys()
    assert not calls
    for sha, path in files.items():
        with path.open("rb") as stream:
            repo.upload(sha, stream, path.stat().st_size)
    calls.clear()
    repo.commit(snapshot, 0)
    assert calls == ["LIST"] * 3
    sha = next(iter(files))
    key = storage._key(source_key(sha))
    objects["private-bucket", key + "-other"] = objects.pop(("private-bucket", key))
    assert repo.plan(snapshot)["missing"] == [sha]
    assert calls == ["LIST"] * 6


def test_s3_small_plans_and_restricted_buckets_use_head(s3, monkeypatch):
    from botocore.exceptions import ClientError

    storage, _, calls = s3

    def denied(**kwargs):
        raise ClientError({"Error": {"Code": "AccessDenied"}}, "ListObjectsV2")

    monkeypatch.setattr(storage.client, "paginate", denied)
    hashes = {f"{i:064x}" for i in range(100)}
    assert storage.missing_sources(hashes) == hashes
    assert calls == ["HEAD"] * len(hashes)
    calls.clear()
    assert storage.missing_sources({"abc"}) == {"abc"}
    assert calls == ["HEAD"]


@pytest.fixture
def hybrid(tmp_path, s3, monkeypatch):
    monkeypatch.setenv("LBX_S3_BUCKET", "private-bucket")
    monkeypatch.setenv("LBX_S3_PREFIX", "archive")

    def build():
        return storage_from_environment(tmp_path / "server")

    return build, s3[1], s3[2]


def upload_image(storage):
    stream = io.BytesIO()
    image = Image.new("RGB", (1700, 1100))
    exif = Image.Exif()
    exif[272] = "Test Camera"
    image.save(stream, "JPEG", exif=exif)
    stream.seek(0)
    storage.put(source_key("abc"), stream)


def test_split_and_cache_defaults_on_cold_and_warm_requests(hybrid, tmp_path):
    build, objects, calls = hybrid
    storage = build()
    assert storage.cache.budget == 10 * 1024**3
    upload_image(storage)
    calls.clear()

    def render(store, size, cap=2400):
        return variant(store, "abc", size=size, fmt="jpeg", cap=cap)

    thumb = render(storage, "small")
    assert calls == ["GET"]
    assert len(objects) == 1
    assert (tmp_path / "server/objects/variants/v1/abc/800.jpeg").read_bytes() == thumb
    calls.clear()
    medium = render(storage, "medium")
    assert calls == ["GET", "GET", "PUT"]
    assert ("private-bucket", "archive/variants/v1/abc/1600.jpeg") in objects
    calls.clear()
    assert render(build(), "medium") == medium
    assert render(build(), "small") == thumb
    assert calls == []
    render(storage, "large", cap=1599)
    assert calls == ["GET"]


def test_all_remote_and_no_lru(hybrid, monkeypatch):
    build, objects, calls = hybrid
    monkeypatch.setenv("LBX_S3_MIN_SIZE", "0")
    monkeypatch.setenv("LBX_S3_CACHE_MIB", "0")
    store = build()
    upload_image(store)
    calls.clear()
    for _ in range(2):
        variant(store, "abc", size="thumb", fmt="webp", cap=0)
    assert calls == ["GET", "GET", "PUT", "GET"]
    assert len(objects) == 2


@pytest.mark.parametrize("first,second", [(1600, 1601), (1601, 1600)])
def test_changing_cutoff_fills_new_store_on_demand_and_keeps_previous_copy(hybrid, monkeypatch, first, second):
    build, objects, calls = hybrid
    monkeypatch.setenv("LBX_S3_CACHE_MIB", "0")

    def restart(cutoff):
        monkeypatch.setenv("LBX_S3_MIN_SIZE", str(cutoff))
        return build()

    def view(store):
        return variant(store, "abc", size="medium", fmt="jpeg", cap=2400)

    store = restart(first)
    upload_image(store)
    expected = view(store)
    remote = ("private-bucket", "archive/variants/v1/abc/1600.jpeg")
    local = store.local.root / "variants/v1/abc/1600.jpeg"
    calls.clear()
    store = restart(second)
    assert not calls
    assert (remote in objects) == (first == 1600)
    assert local.exists() == (first == 1601)
    assert view(store) == expected
    assert objects[remote] == local.read_bytes() == expected
    calls.clear()
    assert view(restart(first)) == expected
    assert calls == (["GET"] if first == 1600 else [])


def test_only_sources_remote_and_cached_remote_hits(hybrid, monkeypatch):
    build, objects, calls = hybrid
    monkeypatch.setenv("LBX_S3_MIN_SIZE", "sources")
    store = build()
    upload_image(store)
    original = variant(store, "abc", size="original", fmt="jpeg", cap=0)
    assert len(objects) == 1
    monkeypatch.setenv("LBX_S3_MIN_SIZE", "1600")
    monkeypatch.setenv("LBX_S3_CACHE_MIB", "2")
    store = build()
    assert store.cache.budget == 2 * 1024**2
    objects["private-bucket", "archive/variants/v1/abc/20000.jpeg"] = original
    calls.clear()
    for _ in range(2):
        assert variant(store, "abc", size="original", fmt="jpeg", cap=0) == original
    assert calls == ["GET"]


def test_reused_display_upload_has_a_clean_local_copy_and_no_extra_remote_copy(hybrid):
    build, objects, calls = hybrid
    storage = build()
    upload_image(storage)
    calls.clear()
    for _ in range(2):
        data = variant(storage, "abc", size="large", fmt="jpeg", cap=2400, display_edge=1700)
        with Image.open(io.BytesIO(data)) as image:
            assert not image.getexif()
    assert calls == ["GET"] and len(objects) == 1


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("LBX_S3_MIN_SIZE", "-1"),
        ("LBX_S3_MIN_SIZE", "bad"),
        ("LBX_S3_CACHE_MIB", "1.5"),
        ("LBX_S3_CACHE_MIB", "-1"),
        ("LBX_S3_PREWARM", "true"),
    ],
)
def test_invalid_storage_configuration_fails_at_startup(hybrid, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(LBXError, match=name):
        hybrid[0]()


@pytest.mark.parametrize(
    "mode,cutoff", [("original", "1600"), ("display", "1600"), ("display", "sources"), ("original", "0")]
)
def test_offline_split_matches_stored_objects(library, hybrid, monkeypatch, capsys, mode, cutoff):
    root, _, owner = library
    manifest = root / "manifest.json"
    formats = ["jpeg", "webp"]
    write_json(manifest, dict(read_json(manifest), upload_mode=mode, max_size=1800, cache_formats=formats))
    build, objects, calls = hybrid
    monkeypatch.setenv("LBX_S3_MIN_SIZE", cutoff)
    store = build()
    monkeypatch.delenv("LBX_S3_BUCKET")
    monkeypatch.delenv("LBX_S3_MIN_SIZE")
    args = ["estimate", str(root), "--s3", "--s3-min-size", cutoff, "--no-progress"]
    assert main(args) == 0
    report = capsys.readouterr().out
    assert not calls

    app = create_app(store.local.root.parent, api_key=owner["api_key"], storage=store)
    connect_to_test_server(monkeypatch, app)
    assert main(["sync", str(root)]) == 0
    uploads = sum(map(len, objects.values()))
    initial = sum(path.stat().st_size for path in store.local.root.rglob("*.*"))
    for _, key in list(objects):
        for size in SIZES:
            for fmt in formats:
                variant(
                    store,
                    key.split("/")[-1],
                    size=size,
                    fmt=fmt,
                    cap=1800,
                    display_edge=600 if mode == "display" else None,
                )
    disk = sum(path.stat().st_size for path in store.local.root.rglob("*.*"))
    remote = sum(map(len, objects.values()))
    with store.cache._connect() as db:
        lru = db.execute("SELECT COALESCE(SUM(size), 0) FROM recent").fetchone()[0]
    assert f"Server variants: ~{byte_size(disk)}" in report
    assert f"Local S3 cache: ~{byte_size(lru)}" in report
    assert f"S3: ~{byte_size(remote)}" in report
    database = 1024**2 + 4096 * 7  # Five directories and two photos.
    assert f"Server disk: ~{byte_size(disk + lru + database)}" in report
    assert f"First sync: ~{byte_size(uploads)} in S3 · ~{byte_size(database + initial)} on disk" in report


def test_s3_cache_and_prewarming_can_be_disabled(library, monkeypatch, capsys):
    root, _, _ = library
    monkeypatch.setenv("LBX_S3_PREWARM", "0")
    monkeypatch.setenv("LBX_S3_CACHE_MIB", "1")
    assert main(["estimate", str(root), "--s3-cache-mib", "0"]) == 0
    report = capsys.readouterr().out
    assert "in S3 · ~1.0 MiB on disk" in report
    assert "Local S3 cache: ~0 B (limit 0 B)" in report
    assert "Server image bounds in pixels: 480, 800" in report
    assert "S3 image bounds in pixels: 1600, 2400" in report


def test_s3_without_sampling_uses_environment_and_only_known_sizes(library, hybrid, capsys):
    root, _, _ = library
    size = sum(p.stat().st_size for p in root.rglob("*.jpg"))
    assert main(["estimate", str(root), "--sample", "0"]) == 0
    assert f"First sync: ~{byte_size(size)} in S3" in capsys.readouterr().out


def test_expanding_a_manifest_selection_only_uploads_new_sources(library, hybrid, tmp_path, monkeypatch):
    root, _, owner = library
    build, objects, _ = hybrid
    app = create_app(tmp_path / "server", api_key=owner["api_key"], storage=build())
    calls = connect_to_test_server(monkeypatch, app)
    manifest = root / "private/manifest.json"
    original = read_json(manifest)
    write_json(manifest, original | {"sync": []})
    sync = ["sync", str(root), "--no-progress"]
    assert main(sync) == 0
    assert list(objects.values()) == [(root / "trips/norway/fjord.jpg").read_bytes()]

    write_json(manifest, original)
    calls.clear()
    assert main(sync) == 0
    assert len(objects) == 2
    assert sum(call.startswith("sources/") for call in calls) == 1
    calls.clear()
    assert main(sync) == 0
    assert calls == ["sync/negotiate"]

    write_json(manifest, original | {"sync": []})
    assert main(sync) == 1
    assert app.extensions["lbx"].state()["revision"] == 2


@pytest.mark.parametrize(
    ("mode", "cap", "formats", "bounds"),
    [
        ("original", 2400, ["jpeg"], [480, 800]),
        ("display", 650, ["jpeg", "webp"], [480, 650]),
        ("original", 0, ["webp"], [480, 800]),
    ],
)
def test_sync_prepares_local_images_at_the_requested_sizes_and_formats(
    library, hybrid, tmp_path, monkeypatch, mode, cap, formats, bounds
):
    root, _, owner = library
    path = root / "manifest.json"
    write_json(path, dict(read_json(path), upload_mode=mode, max_size=cap, cache_formats=formats))
    build, objects, calls = hybrid
    server = tmp_path / "server"
    app = create_app(server, api_key=owner["api_key"], storage=build())
    connect_to_test_server(monkeypatch, app)
    assert main(["sync", str(root)]) == 0
    assert len(objects) == 2 and "GET" not in calls
    files = list((server / "objects").rglob("*.*"))
    assert len(files) == 2 * len(formats) * len(bounds)
    assert {f.name for f in files} == {f"{b}.{fmt}" for b in bounds for fmt in formats}
    calls.clear()
    repo = app.extensions["lbx"]
    token = source_id(repo, "fjord.jpg")
    client = app.test_client()
    for fmt in formats:
        resp = client.get(f"/_/m/{token}?size=small&fmt={fmt}")
        assert resp.status_code == 200
        with Image.open(io.BytesIO(resp.data)) as image:
            assert not image.getexif()
    secret = source_id(repo, "secret.jpg")
    assert client.get(f"/_/m/{secret}?size=thumb").status_code == 404
    assert not calls


def test_prewarm_can_be_disabled_and_misses_still_render(library, hybrid, tmp_path, monkeypatch):
    root, _, owner = library
    monkeypatch.setenv("LBX_S3_PREWARM", "0")
    build, _, calls = hybrid
    app = create_app(tmp_path / "server", api_key=owner["api_key"], storage=build())
    connect_to_test_server(monkeypatch, app)
    assert main(["sync", str(root)]) == 0
    assert not (tmp_path / "server/objects/variants").exists()
    calls.clear()
    token = source_id(app.extensions["lbx"], "fjord.jpg")
    for _ in range(2):
        assert app.test_client().get(f"/_/m/{token}?size=small").status_code == 200
    assert calls == ["GET"]


@pytest.mark.parametrize("query", ["cap=800&fmt=png", "cap=oops&fmt=jpeg", "cap=-1&fmt=jpeg", "cap=800"])
def test_bad_preview_settings_rejected_before_writing(hybrid, tmp_path, library, query):
    root, _, owner = library
    build, objects, calls = hybrid
    server = tmp_path / "server"
    app = create_app(server, api_key=owner["api_key"], storage=build())
    payload = (root / "trips/norway/fjord.jpg").read_bytes()
    digest = hashlib.sha256(payload).hexdigest()
    response = app.test_client().put(
        f"/_/api/v1/sources/{digest}?{query}", data=payload, headers={"Authorization": "Bearer " + owner["api_key"]}
    )
    assert response.status_code == 400
    assert not calls and not objects and not list((server / "objects").iterdir())
