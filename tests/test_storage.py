import io
import stat

import pytest

from lbx.storage import FilesystemStorage, S3Storage
from lbx.util import read_json, write_json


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


def test_s3_uses_identical_portable_keys(monkeypatch):
    boto3 = pytest.importorskip("boto3")
    from botocore.exceptions import ClientError

    objects = {}

    class FakeS3:
        def head_object(self, *, Bucket, Key):
            if (Bucket, Key) not in objects:
                raise ClientError({"Error": {"Code": "404"}}, "HeadObject")

        def get_object(self, *, Bucket, Key):
            return {"Body": io.BytesIO(objects[(Bucket, Key)])}

        def upload_fileobj(self, stream, bucket, key):
            objects[(bucket, key)] = stream.read()

    monkeypatch.setattr(boto3, "client", lambda *args, **kwargs: FakeS3())
    storage = S3Storage("private-bucket", prefix="archive")
    assert not storage.exists("sources/ab/hash")
    storage.put("sources/ab/hash", io.BytesIO(b"photo"))
    assert storage.exists("sources/ab/hash")
    with storage.open("sources/ab/hash") as source:
        assert source.read() == b"photo"
    assert ("private-bucket", "archive/sources/ab/hash") in objects
