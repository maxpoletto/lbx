import io
import subprocess
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError

import pytest
from PIL import Image
from werkzeug.serving import make_server

from lbx.cli import initialize
from lbx.library import scan
from lbx.storage import S3Storage, storage_from_environment
from lbx.util import read_json, write_json
from lbx.web import create_app

OWNER_KEY = "owner-" + "x" * 40


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    # Keep local deployment settings and credentials out of temporary libraries.
    for name in (
        "LBX_API_KEY",
        "LBX_SERVER",
        "LBX_S3_BUCKET",
        "LBX_S3_MIN_SIZE",
        "LBX_S3_PREWARM",
        "LBX_S3_CACHE_MIB",
        "LBX_PROXY_HOPS",
    ):
        monkeypatch.delenv(name, raising=False)


def connect_to_test_server(monkeypatch, app, before_upload=None, after_upload=None):
    """Send real Client requests through Flask's WSGI client without a socket."""
    client = app.test_client()
    calls = []

    def open_request(request, *, timeout):
        assert request.selector.startswith("/_/api/v1/")
        calls.append(request.selector.removeprefix("/_/api/v1/"))
        method = request.get_method()
        if method == "PUT" and before_upload:
            before_upload()
        response = client.open(request.selector, method=method, data=request.data, headers=request.header_items())
        body = io.BytesIO(response.data)
        if response.status_code >= 400:
            raise HTTPError(request.full_url, response.status_code, response.status, response.headers, body)
        if method == "PUT" and after_upload:
            after_upload(request.data)
        return body

    monkeypatch.setattr("lbx.cli.urlopen", open_request)
    return calls


def source_id(repo, filename):
    with repo.connect() as db:
        return db.execute(
            "SELECT s.public_id FROM sources s JOIN media m ON m.source_hash=s.hash WHERE m.filename=?", (filename,)
        ).fetchone()[0]


def photo(path, color="#476b63", *, orientation=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGB", (600, 400), color)
    exif = Image.Exif()
    if orientation:
        exif[274] = orientation
    exif[272] = "Prototype Camera"
    exif[306] = "2025:06:01 10:30:00"
    image.save(path, exif=exif)


@pytest.fixture
def library(tmp_path):
    root = tmp_path / "master"
    credentials_path = initialize(root, name="Our photographs", author="A photographer")
    # Viewer and workflow fixtures start with a visible gallery.
    manifest = root / "manifest.json"
    write_json(manifest, dict(read_json(manifest), default_hidden=False))
    credentials = read_json(credentials_path)
    credentials["api_key"] = OWNER_KEY
    credentials["access"] = {
        "outer": {"token": "outer-secret-" + "a" * 32, "expires_at": None},
        "inner": {"token": "inner-secret-" + "b" * 32, "expires_at": None},
    }
    write_json(credentials_path, credentials, private=True)
    write_json(root / "trips/manifest.json", {"title": "Journeys", "tags": ["travel"]})
    write_json(
        root / "trips/norway/manifest.json",
        {
            "title": {"en": "Norway", "it": "Norvegia"},
            "tags": ["summer"],
            "aliases": ["north"],
            "media": {
                "fjord.jpg": {
                    "title": "A mountain morning",
                    "caption": {"en": "Above the fjord", "it": "Sopra il fiordo"},
                }
            },
        },
    )
    photo(root / "trips/norway/fjord.jpg")
    write_json(root / "private/manifest.json", {"title": "Secret folder", "visibility": "private", "access": ["outer"]})
    write_json(
        root / "private/family/manifest.json", {"title": "Secret album", "visibility": "private", "access": ["inner"]}
    )
    photo(root / "private/family/secret.jpg", "#9b4463")
    return root, credentials_path, credentials


@pytest.fixture
def deployed(library, tmp_path):
    root, _, credentials = library
    app = create_app(tmp_path / "server", api_key=credentials["api_key"])
    app.testing = True
    repo = app.extensions["lbx"]
    snapshot, files, _ = scan(root, credentials)
    for source_hash, path in files.items():
        repo.upload(source_hash, io.BytesIO(path.read_bytes()), path.stat().st_size)
    repo.commit(snapshot, 0)
    return app, repo, snapshot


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
            assert Prefix in ("archive/sources/", "archive/variants/v1/")
            keys = [key for bucket, key in objects if bucket == Bucket and key.startswith(Prefix)]
            for i in range(0, len(keys), 50):
                calls.append("LIST")
                yield {"Contents": [{"Key": key, "Size": len(objects[Bucket, key])} for key in keys[i : i + 50]]}

        def delete_objects(self, *, Bucket, Delete):
            calls.append("DELETE")
            assert 1 <= len(Delete["Objects"]) <= 1000
            for item in Delete["Objects"]:
                assert item["Key"].startswith("archive/variants/v1/")
                del objects[Bucket, item["Key"]]
            return {}

        def get_object(self, *, Bucket, Key):
            calls.append("GET")
            if (Bucket, Key) not in objects:
                raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
            return {"Body": io.BytesIO(objects[(Bucket, Key)])}

        def upload_fileobj(self, stream, bucket, key):
            calls.append("PUT")
            objects[(bucket, key)] = stream.read()
            stream.close()

    client = FakeS3()
    monkeypatch.setattr(boto3, "client", lambda *args, **kwargs: client)
    storage = S3Storage("private-bucket", prefix="archive")
    return storage, objects, calls


@pytest.fixture
def hybrid(tmp_path, s3, monkeypatch):
    monkeypatch.setenv("LBX_S3_BUCKET", "private-bucket")
    monkeypatch.setenv("LBX_S3_PREFIX", "archive")

    def build():
        return storage_from_environment(tmp_path / "server")

    return build, s3[1], s3[2]


def run_browser_test(app, script_name):
    script = Path(__file__).parents[1] / "tools" / script_name
    with make_server("127.0.0.1", 0, app, threaded=True) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            subprocess.run(["node", script, f"http://127.0.0.1:{server.server_port}"], check=True, timeout=60)
        finally:
            server.shutdown()
            thread.join()
