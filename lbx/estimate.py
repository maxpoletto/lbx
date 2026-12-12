"""Read-only capacity planning for a fresh LBX server."""

import sys
from collections import Counter

from .images import (MAX_UPLOAD_BYTES, SIZES, UPLOAD_SPOOL_BYTES, encode_variant,
                     open_source, resize_variant, variant_bound)
from .library import hash_source, inventory, stamp
from .progress import ProgressEvent, byte_size
from .util import LBXError, read_json


def unique_sources(tree, progress):
    """Only same-size files can be duplicates. Hash those on cache misses."""
    counts = Counter(stat.st_size for _, stat in tree.photos())
    cache_path = tree.root / ".lbx/hash-cache.json"
    cache = {}
    if any(n > 1 for n in counts.values()) and cache_path.exists():
        cache = read_json(cache_path)
    sources, pending, by_hash = [], [], {}
    for path, stat in tree.photos():
        if counts[stat.st_size] == 1:
            sources.append((path, stat))
            continue
        entry = cache.get(path.relative_to(tree.root).as_posix(), {})
        if entry.get("stamp") == stamp(stat) and entry.get("hash"):
            by_hash[entry["hash"]] = (path, stat)
        else:
            pending.append((path, stat))

    total = sum(stat.st_size for _, stat in pending)
    done = 0
    for index, (path, stat) in enumerate(pending):
        progress(ProgressEvent("Deduplicating", index, len(pending), done, total, detail=path.name))
        try:
            entry = hash_source(path, stamp(stat))
        except (LBXError, OSError) as exc:
            raise LBXError(f"{path}: {exc}") from exc
        by_hash[entry["hash"]] = (path, stat)
        done += stat.st_size
    if pending:
        progress(ProgressEvent("Deduplicating", len(pending), len(pending), done, total, finished=True))
    sources.extend(by_hash.values())
    return sources


def cache_estimate(sources, bounds, sample_size, progress):
    """Measure one representative per file-size band, weighted by band population."""
    ordered = sorted(sources, key=lambda item: (item[1].st_size, item[0]))
    count = min(len(ordered), sample_size)
    totals = {"webp": 0, "jpeg": 0}
    for index in range(count):
        start = index * len(ordered) // count
        end = (index + 1) * len(ordered) // count
        path, stat = ordered[(start + end) // 2]
        progress(ProgressEvent("Sampling", index, count, detail=path.name))
        try:
            with open_source(path) as original:
                for bound in bounds:
                    with resize_variant(original, bound) as image:
                        for fmt in totals:
                            with encode_variant(image, fmt) as output:
                                totals[fmt] += output.getbuffer().nbytes * (end - start)
            if stamp(path.stat()) != stamp(stat):
                raise LBXError("file changed while estimating storage")
        except (LBXError, OSError) as exc:
            raise LBXError(f"{path}: {exc}") from exc
    progress(ProgressEvent("Sampling", count, count, finished=True))
    return totals


def estimate_library(root, credentials, sample_size, progress):
    if sample_size < 0:
        raise LBXError("--sample must be zero or a positive number")
    tree = inventory(root, credentials, progress=progress)
    sources = unique_sources(tree, progress)
    photos = sum(len(items) for _, items, _ in tree.albums)
    originals = sum(stat.st_size for _, stat in sources)
    largest = max((stat.st_size for _, stat in sources), default=0)
    scratch = largest if largest > UPLOAD_SPOOL_BYTES else 0
    # A planning allowance for ordinary metadata and indexes, not a size limit.
    database = 1024 * 1024 + 4096 * (photos + len(tree.nodes))
    initial = originals + database + scratch
    progress.clear()
    for warning in tree.warnings:
        print(f"Warning: {warning}", file=sys.stderr)
    for path, stat in sources:
        if stat.st_size > MAX_UPLOAD_BYTES:
            print(f"Warning: {path} exceeds the 128 MiB upload limit and is included in the estimate.", file=sys.stderr)
    print(f"Fresh server · {photos:,} photographs · {len(sources):,} unique originals")
    print(f"Originals to store: {byte_size(originals)} ({originals:,} bytes)")
    if photos > len(sources):
        saved = sum(stat.st_size for _, stat in tree.photos()) - originals
        print(f"Space saved by deduplication: {byte_size(saved)}")
    print(f"SQLite allowance: {byte_size(database)}")
    print(f"Temporary upload space: {byte_size(scratch)}")
    print(f"Estimated space for initial sync: {byte_size(initial)}", flush=True)
    if not sample_size or not sources:
        print("On-demand image cache excluded.")
        return

    bounds = sorted({variant_bound(size, tree.site["max_size"]) for size in SIZES})
    variants = cache_estimate(sources, bounds, sample_size, progress)
    progress.clear()
    count = min(sample_size, len(sources))
    print(f"\nOn-demand cache · sampled {count:,} of {len(sources):,} originals")
    print("Image bounds in pixels: " + ", ".join(map(str, bounds)))
    print(f"All sizes in WebP: ~{byte_size(variants['webp'])}")
    print(f"All sizes in JPEG: ~{byte_size(variants['jpeg'])}")
    full = originals + database + sum(variants.values())
    print(f"Originals, SQLite and all sizes in both formats: ~{byte_size(full)}")
    print(f"Suggested capacity with upload space and 20% extra: ~{byte_size((full + scratch) * 1.2)}")
