"""Backend-independent, immutable object keys. Credentials never enter metadata."""

import io
import os
import tempfile
from pathlib import Path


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
        target = self._path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=target.parent, prefix=".upload-")
        try:
            with os.fdopen(fd, "wb") as out:
                while chunk := stream.read(1024 * 1024):
                    out.write(chunk)
                out.flush()
                os.fsync(out.fileno())
            os.replace(temporary, target)
        finally:
            Path(temporary).unlink(missing_ok=True)


class S3Storage:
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
            if exc.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
                return False
            raise

    def open(self, key):
        response = self.client.get_object(Bucket=self.bucket, Key=self._key(key))
        with response["Body"] as body:
            return io.BytesIO(body.read())

    def put(self, key, stream):
        # S3 only exposes a completed PUT; readers never see partial objects.
        self.client.upload_fileobj(stream, self.bucket, self._key(key))


def storage_from_environment(data_dir):
    bucket = os.getenv("LBX_S3_BUCKET")
    if bucket:
        return S3Storage(bucket, prefix=os.getenv("LBX_S3_PREFIX", "lbx"),
                         endpoint=os.getenv("LBX_S3_ENDPOINT"), region=os.getenv("AWS_DEFAULT_REGION"))
    return FilesystemStorage(Path(data_dir) / "objects")
