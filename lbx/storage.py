"""Backend-independent, immutable object keys. Credentials never enter metadata."""

import io
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from .disk_cache import DiskCache
from .images import MAX_SIZE_LIMIT, source_key
from .util import LBXError, atomic_writer


@dataclass(frozen=True)
class S3Layout:
    """Placement rules shared by the server and offline capacity planner."""

    min_size: int = 1600
    cache_bytes: int = 10240 * 1024**2
    prewarm: bool = True

    def on_disk(self, bound):
        return bound < self.min_size

    @classmethod
    def from_environment(cls, *, min_size=None, cache_mib=None):
        def number(name, value, alternative=""):
            if not value.isdecimal():
                raise LBXError(f"{name} must be a nonnegative integer{alternative}")
            return int(value)

        if min_size is None:
            min_size = os.getenv("LBX_S3_MIN_SIZE", str(cls.min_size))
        if cache_mib is None:
            cache_mib = os.getenv("LBX_S3_CACHE_MIB", str(cls.cache_bytes // 1024**2))
        cutoff = MAX_SIZE_LIMIT + 1 if min_size == "sources" else number("LBX_S3_MIN_SIZE", min_size, " or 'sources'")
        budget = number("LBX_S3_CACHE_MIB", cache_mib)
        prewarm = os.getenv("LBX_S3_PREWARM", "1")
        if prewarm not in ("0", "1"):
            raise LBXError("LBX_S3_PREWARM must be 0 or 1")
        return cls(cutoff, budget * 1024**2, prewarm == "1")


class Storage:
    cache = None
    prewarm = False

    def variant_store(self, bound):
        return self

    def missing_sources(self, hashes):
        return {sha for sha in hashes if not self.exists(source_key(sha))}


class FilesystemStorage(Storage):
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

    def open_range(self, key, start, stop):
        stream = self.open(key)
        stream.seek(start)
        return stream

    def put(self, key, stream):
        with atomic_writer(self._path(key)) as out:
            shutil.copyfileobj(stream, out, length=1024 * 1024)


class S3Storage(Storage):
    MISSING_CODES = ("404", "NoSuchKey", "NotFound")

    def __init__(self, bucket, *, prefix="lbx", endpoint=None, region=None, local=None, layout=S3Layout(), cache=None):
        import boto3

        self.prewarm = layout.prewarm and local is not None and layout.min_size > 0
        self.local = local
        self.layout = layout
        self.cache = cache
        self.bucket = bucket
        self.prefix = prefix.strip("/")
        self.client = boto3.client("s3", endpoint_url=endpoint, region_name=region)

    def variant_store(self, bound):
        if self.local is not None and self.layout.on_disk(bound):
            return self.local
        return self

    def _key(self, key):
        return f"{self.prefix}/{key}" if self.prefix else key

    def list_objects(self, directory):
        """Stream keys relative to this library, without downloading objects."""
        prefix = self._key(directory)
        pages = self.client.get_paginator("list_objects_v2")
        for page in pages.paginate(Bucket=self.bucket, Prefix=prefix):
            for obj in page.get("Contents", ()):
                key = obj["Key"]
                if key.startswith(prefix):
                    yield key.removeprefix(self._key("")), obj["Size"]

    def delete_variants(self, keys):
        """Delete one batch of generated images. S3 can return per-key errors on HTTP 200."""
        if any(not key.startswith("variants/v1/") for key in keys):
            raise LBXError("S3 cleanup only accepts variant keys")
        objects = [{"Key": self._key(key)} for key in keys]
        response = self.client.delete_objects(Bucket=self.bucket, Delete={"Objects": objects, "Quiet": True})
        if errors := response.get("Errors"):
            first = errors[0]
            raise LBXError(
                f"S3 could not delete {first['Key']} ({first['Code']}). "
                "Other deletions may have succeeded. Run audit again."
            )

    def missing_sources(self, hashes):
        from botocore.exceptions import ClientError

        # A single HEAD is cheaper for a small gallery in a large prefix.
        if len(hashes) < 64:
            return super().missing_sources(hashes)
        missing = {source_key(sha): sha for sha in hashes}
        try:
            for key, _ in self.list_objects("sources/"):
                missing.pop(key, None)
                if not missing:
                    break
        except ClientError as exc:
            if exc.response["Error"]["Code"] not in ("403", "AccessDenied"):
                raise
            # Some installations grant object access without bucket listing.
            return super().missing_sources(hashes)
        return set(missing.values())

    def exists(self, key):
        from botocore.exceptions import ClientError

        try:
            self.client.head_object(Bucket=self.bucket, Key=self._key(key))
            return True
        except ClientError as exc:
            if exc.response["Error"]["Code"] in self.MISSING_CODES:
                return False
            raise

    def _object(self, key, **options):
        from botocore.exceptions import ClientError

        try:
            return self.client.get_object(Bucket=self.bucket, Key=self._key(key), **options)
        except ClientError as exc:
            if exc.response["Error"]["Code"] in self.MISSING_CODES:
                raise FileNotFoundError(key) from exc
            raise

    def open_range(self, key, start, stop):
        response = self._object(key, Range=f"bytes={start}-{stop - 1}")
        if not response.get("ContentRange", "").startswith(f"bytes {start}-{stop - 1}/"):
            response["Body"].close()
            raise LBXError("Storage returned an unexpected video range")
        return response["Body"]

    def open(self, key):
        response = self._object(key)
        with response["Body"] as body:
            return io.BytesIO(body.read())

    def put(self, key, stream):
        # S3 only exposes a completed PUT; readers never see partial objects.
        self.client.upload_fileobj(stream, self.bucket, self._key(key))


def s3_from_environment(data_dir=None):
    """Omit the data directory for inspection without creating or trimming local storage."""
    bucket = os.getenv("LBX_S3_BUCKET")
    if not bucket:
        return None

    layout = S3Layout.from_environment()
    return S3Storage(
        bucket,
        layout=layout,
        prefix=os.getenv("LBX_S3_PREFIX", "lbx"),
        endpoint=os.getenv("LBX_S3_ENDPOINT"),
        region=os.getenv("AWS_DEFAULT_REGION"),
        local=FilesystemStorage(data_dir / "objects") if data_dir else None,
        cache=DiskCache(data_dir / "s3-cache.sqlite3", layout.cache_bytes) if data_dir else None,
    )


def storage_from_environment(data_dir):
    data_dir = Path(data_dir)
    return s3_from_environment(data_dir) or FilesystemStorage(data_dir / "objects")
