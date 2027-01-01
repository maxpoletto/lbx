"""Check the running container's S3 configuration without uploading anything."""

from lbx.storage import S3Storage, storage_from_environment

storage = storage_from_environment("/data")
if not isinstance(storage, S3Storage):
    raise SystemExit("S3 is inactive. Check COMPOSE_FILE and recreate the lbx service.")
storage.client.head_bucket(Bucket=storage.bucket)
print(storage.client.meta.endpoint_url, storage.bucket, storage.prefix)
