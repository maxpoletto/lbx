"""Inspect disk and S3 storage against the last published snapshot."""

import json
import os
import re
import sys
from collections import Counter, defaultdict
from contextlib import contextmanager

from .db import published_catalog
from .disk_cache import DiskCache
from .images import cache_formats, reuse_display_jpeg, source_key, stored_display_edge, variant_bounds
from .progress import ProgressDisplay, ProgressEvent, byte_size, quantity
from .storage import s3_from_environment
from .util import LBXError, is_digest


def object_files(base, directory_pattern):
    if not base.exists():
        return
    with os.scandir(base) as folders:
        for folder in folders:
            if not folder.is_dir(follow_symlinks=False) or not re.fullmatch(directory_pattern, folder.name):
                continue
            with os.scandir(folder.path) as files:
                for entry in files:
                    if entry.is_file(follow_symlinks=False):
                        yield folder.name, entry


def disk_objects(root, *, include_sources):
    """Only traverse regular files in LBX's current object layout."""
    sources = root / "sources"
    variants = root / "variants/v1"
    for directory in (root, sources, variants.parent, variants):
        if directory.is_symlink():
            raise LBXError(f"Cannot audit a symlinked object directory: {directory}")
    if include_sources:
        for shard, entry in object_files(sources, "[0-9a-f]{2}"):
            yield f"sources/{shard}/{entry.name}", entry.stat(follow_symlinks=False).st_size
    for sha, entry in object_files(variants, "[0-9a-f]{64}"):
        yield f"variants/v1/{sha}/{entry.name}", entry.stat(follow_symlinks=False).st_size


@contextmanager
def audit_bucket(include_sources):
    if not os.getenv("LBX_S3_BUCKET"):
        yield None
        return
    if include_sources:
        raise LBXError("--include-sources is filesystem only. S3 audit preserves all uploads.")
    try:
        from botocore.exceptions import BotoCoreError, ClientError

        bucket = s3_from_environment()
        yield bucket
    except ImportError as exc:
        raise LBXError("Install lbx[s3] to audit an S3 server") from exc
    except (BotoCoreError, ClientError) as exc:
        raise LBXError(f"S3 audit failed: {exc}. Resolve the error and run audit again.") from exc


def inventory(root, cache_path, bucket):
    if bucket:
        for directory in ("sources/", "variants/v1/"):
            for key, size in bucket.list_objects(directory):
                yield "S3", key, size
        for key, size in DiskCache.entries(cache_path):
            yield "LRU", key, size
    for key, size in disk_objects(root, include_sources=bucket is None):
        yield "Disk", key, size


class UploadInventory:
    """Check each uploaded object against all references in the published catalog."""

    def __init__(self, db, site):
        # All media protect their uploads, including hidden and private albums.
        live = {row[0] for row in db.execute("SELECT DISTINCT source_hash FROM media")}
        images = live.copy()
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='videos'").fetchone():
            live.update(
                row[0]
                for row in db.execute(
                    "SELECT playback_hash FROM videos UNION SELECT original_hash FROM videos WHERE original_hash IS NOT NULL"
                )
            )
        protected = live.copy()
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='trash'").fetchone():
            protected.update(
                sha
                for row in db.execute("SELECT source_hash,playback_hash,original_hash FROM trash")
                for sha in row
                if sha
            )
        expected = {}
        self.edges = {}
        for sha, size, metadata in db.execute("SELECT hash,byte_size,metadata FROM sources"):
            expected[sha] = size
            if sha in images:
                self.edges[sha] = stored_display_edge(site, metadata)
        if protected - expected.keys():
            raise LBXError("The database has media without source records. Repair the library before purging.")
        self.expected = expected
        self.live = live
        self.missing = protected
        self.unused = expected.keys() - protected
        self.stale = self.unused.copy()
        self.wrong_size = []

    def classify(self, key, size):
        sha = key.rsplit("/", 1)[-1]
        if not is_digest(sha) or key != source_key(sha):
            return None
        if sha not in self.expected:
            return "Untracked uploads"
        if sha in self.unused:
            self.stale.discard(sha)
            return "Unused uploads"
        self.missing.discard(sha)
        if size != self.expected[sha]:
            self.wrong_size.append(sha)
        return "Live uploads" if sha in self.live else "Trash uploads"

    def check(self):
        for sha in sorted(self.missing):
            print(f"Missing upload: {source_key(sha)}", file=sys.stderr)
        for sha in sorted(self.wrong_size):
            print(f"Wrong upload size: {source_key(sha)}", file=sys.stderr)
        if self.missing or self.wrong_size:
            raise LBXError("Live or trash uploads need repair. No files were removed.")


class CachePolicy:
    def __init__(self, site, edges, bucket):
        self.formats = cache_formats(site)
        self.bounds = variant_bounds(site)
        self.edges = edges
        self.layout = bucket.layout if bucket else None

    def classify(self, store, key):
        if store == "LRU" and (match := re.fullmatch(r"display/v1/([0-9a-f]{64})", key)):
            # One stripped display JPEG can satisfy several S3 bounds.
            edge = self.edges.get(match[1])
            if "jpeg" in self.formats and any(
                not self.layout.on_disk(b) and reuse_display_jpeg("jpeg", b, edge) for b in self.bounds
            ):
                return "Current cache"
            return "Obsolete cache"
        match = re.fullmatch(r"variants/v1/([0-9a-f]{64})/([1-9][0-9]{0,4})\.(jpeg|webp)", key)
        if not match:
            return None
        sha, bound, fmt = match[1], int(match[2]), match[3]
        if sha not in self.edges or fmt not in self.formats or bound not in self.bounds:
            return "Obsolete cache"
        local = self.layout is None or self.layout.on_disk(bound)
        if local != (store == "Disk"):
            return "Old placement"
        # Local S3 variants intentionally keep a copy even if the upload fits.
        if (not local or self.layout is None) and reuse_display_jpeg(fmt, bound, self.edges[sha]):
            return "Obsolete cache"
        return "Current cache"


def remove_selected(selected, bucket, root, cache_path):
    # A denied or partial S3 deletion must surface before touching disk.
    with ProgressDisplay(compact=True) as progress:
        remote = selected["S3"]
        for start in range(0, len(remote), 1000):
            progress(ProgressEvent("Purging S3", start, len(remote)))
            bucket.delete_variants(remote[start : start + 1000])
        if selected["LRU"]:
            DiskCache.discard(cache_path, selected["LRU"])
        for index, key in enumerate(selected["Disk"]):
            progress(ProgressEvent("Purging disk", index, len(selected["Disk"])))
            (root / key).unlink()


def audit(data, *, purge=False, include_sources=False, verbose=False):
    root = data / "objects"
    cache_path = data / "s3-cache.sqlite3"
    with published_catalog(data, writable=purge) as (db, state), audit_bucket(include_sources) as bucket:
        site = json.loads(state["site"])
        uploads = UploadInventory(db, site)
        policy = CachePolicy(site, uploads.edges, bucket)
        counts, sizes, reclaim = Counter(), Counter(), Counter()
        selected = defaultdict(list)
        with ProgressDisplay(compact=True, enabled=not verbose) as progress:
            for store, key, size in inventory(root, cache_path, bucket):
                if key.startswith("sources/") and store != "LRU":
                    group = uploads.classify(key, size)
                else:
                    group = policy.classify(store, key)
                if group is None:
                    continue
                counts[group] += 1
                sizes[group] += size
                if group in ("Obsolete cache", "Old placement") or (include_sources and group == "Unused uploads"):
                    selected[store].append(key)
                    reclaim[store] += size
                if verbose and group not in ("Live uploads", "Current cache"):
                    print(f"{group}  {byte_size(size):>11}  {store}  {key}")
                progress(ProgressEvent(f"Checking {store}", counts.total(), bytes_done=sizes.total()))

        print(f"Server revision {state['revision']} · {root}")
        if bucket:
            cutoff = os.getenv("LBX_S3_MIN_SIZE", str(bucket.layout.min_size))
            print(f"s3://{bucket.bucket}/{bucket.prefix} · LBX_S3_MIN_SIZE={cutoff}")
            print(f"Local S3 cache (LRU) · {cache_path}")
        print(f"{'Category':<18} {'Items' if bucket else 'Files':>8}  {'Size':>11}")
        for group in (
            "Live uploads",
            "Trash uploads",
            "Current cache",
            "Old placement",
            "Obsolete cache",
            "Unused uploads",
            "Untracked uploads",
        ):
            if group == "Old placement" and not bucket:
                continue
            print(f"{group:<18} {counts[group]:>8,}  {byte_size(sizes[group]):>11}")
        if bucket:
            print(
                "Selected for cleanup · "
                + " · ".join(f"{store} {byte_size(reclaim[store])}" for store in ("Disk", "S3", "LRU"))
            )
        if uploads.stale:
            print(f"Unused upload records without files: {len(uploads.stale):,}")
            if verbose:
                for sha in sorted(uploads.stale):
                    print(f"  {source_key(sha)}")
        if counts["Untracked uploads"]:
            print("Untracked uploads have no database record and are always preserved.")
        if (counts["Unused uploads"] or uploads.stale) and not include_sources and not bucket:
            print("Unused uploads are preserved. Review --include-sources before deleting possible originals.")
        uploads.check()
        total = reclaim.total()
        file_count = sum(map(len, selected.values()))
        unit = "item" if bucket else "file"
        summary = f"{quantity(file_count, unit)} ({byte_size(total)})"
        if include_sources and uploads.stale:
            stale = len(uploads.stale)
            summary += " and " + quantity(stale, "stale database record")
        if not purge:
            print(f"Would remove {summary}. Preview only.")
            if selected or (include_sources and uploads.stale):
                print("Add --purge to apply this selection.")
            return
        remove_selected(selected, bucket, root, cache_path)
        if include_sources:
            # Also retire mappings for files already absent after an interrupted purge.
            db.execute("CREATE TEMP TABLE unused(hash TEXT PRIMARY KEY)")
            db.executemany("INSERT INTO unused VALUES(?)", ((sha,) for sha in uploads.unused))
            db.execute("DELETE FROM display_sources WHERE source_hash IN (SELECT hash FROM unused)")
            db.execute("DELETE FROM sources WHERE hash IN (SELECT hash FROM unused)")
    print(f"Removed {summary}.")
