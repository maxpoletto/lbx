import io

import pytest

from lbx.storage import FilesystemStorage, S3Storage


def test_filesystem_atomic_replace_and_containment(tmp_path):
    storage = FilesystemStorage(tmp_path)
    storage.put("sources/ab/hash", io.BytesIO(b"complete"))
    assert storage.open("sources/ab/hash").read() == b"complete"

    class BrokenStream:
        def read(self, amount):
            raise OSError("connection lost")

    with pytest.raises(OSError):
        storage.put("sources/ab/hash", BrokenStream())
    assert storage.open("sources/ab/hash").read() == b"complete"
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
    assert storage.open("sources/ab/hash").read() == b"photo"
    assert ("private-bucket", "archive/sources/ab/hash") in objects
