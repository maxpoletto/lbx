"""Backend-independent, immutable object keys. Credentials never enter metadata."""

import io
import os
import shutil
from pathlib import Path

from .util import atomic_writer


class FilesystemStorage:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key):
        # Keys are generated internally, but enforce containment at this boundary too.
        parts = key.split("/")
        if any(p in ("", ".", "..") or "\\" in p for p in parts):
            raise ValueError("Invalid storage key")
        return self.root.joinpath(*parts)

    def exists(self, key):
        return self._path(key).is_file()

    def open(self, key):
        return self._path(key).open("rb")

    def put(self, key, stream):
        with atomic_writer(self._path(key)) as out:
            shutil.copyfileobj(stream, out, length=1024 * 1024)


class S3Storage:
    MISSING_CODES = ("404", "NoSuchKey", "NotFound")

    def __init__(self, bucket, *, prefix="lbx", endpoint=None, region=None):
        import boto3

        self.bucket = bucket
        self.prefix = prefix.strip("/")
        self.client = boto3.client("s3", endpoint_url=endpoint, region_name=region)

    def _key(self, key):
        return f"{self.prefix}/{key}" if self.prefix else key

    def exists(self, key):
        from botocore.exceptions import ClientError

        try:
            self.client.head_object(Bucket=self.bucket, Key=self._key(key))
            return True
        except ClientError as exc:
            if exc.response["Error"]["Code"] in self.MISSING_CODES:
                return False
            raise

    def open(self, key):
        from botocore.exceptions import ClientError

        try:
            response = self.client.get_object(Bucket=self.bucket, Key=self._key(key))
        except ClientError as exc:
            if exc.response["Error"]["Code"] in self.MISSING_CODES:
                raise FileNotFoundError(key) from exc
            raise
        with response["Body"] as body:
            return io.BytesIO(body.read())

    def put(self, key, stream):
        # S3 only exposes a completed PUT; readers never see partial objects.
        self.client.upload_fileobj(stream, self.bucket, self._key(key))


def storage_from_environment(data_dir):
    bucket = os.getenv("LBX_S3_BUCKET")
    if bucket:
        return S3Storage(
            bucket,
            prefix=os.getenv("LBX_S3_PREFIX", "lbx"),
            endpoint=os.getenv("LBX_S3_ENDPOINT"),
            region=os.getenv("AWS_DEFAULT_REGION"),
        )
    return FilesystemStorage(Path(data_dir) / "objects")
