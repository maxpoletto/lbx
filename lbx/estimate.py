"""Read-only capacity planning for an empty LBX server."""

import io
import sys
from collections import Counter, defaultdict

from .images import (
    CACHE_FORMATS,
    DEFAULT_CACHE_FORMATS,
    MAX_UPLOAD_BYTES,
    UPLOAD_SPOOL_BYTES,
    cache_formats,
    display_copy,
    encode_variant,
    open_source,
    resize_variant,
    reuse_display_jpeg,
    variant_bounds,
)
from .library import hash_source, inventory, stamp
from .progress import ProgressEvent, byte_size, quantity
from .tree import print_selected_sizes
from .util import LBXError

CAPACITY_MARGIN_PERCENT = 20


def suggested_capacity(stored, scratch):
    return (stored + scratch) * (1 + CAPACITY_MARGIN_PERCENT / 100)


def print_suggested_capacity(stored, scratch):
    capacity = suggested_capacity(stored, scratch)
    print(f"Suggested capacity with upload space and {CAPACITY_MARGIN_PERCENT}% extra: ~{byte_size(capacity)}")


def source_groups(tree, progress, *, video=False):
    """Only same-size files can be duplicates. Hash those on cache misses."""
    files = tree.videos if video else list(tree.photos())
    counts = Counter(stat.st_size for _, stat in files)
    cache = tree.cached_photos() if not video and any(n > 1 for n in counts.values()) else {}
    sources, pending, by_hash = [], [], defaultdict(list)
    for path, stat in files:
        if counts[stat.st_size] == 1:
            sources.append([(path, stat)])
            continue
        if entry := cache.get(path):
            by_hash[entry["hash"]].append((path, stat))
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
        by_hash[entry["hash"]].append((path, stat))
        done += stat.st_size
    if pending:
        progress(ProgressEvent("Deduplicating", len(pending), len(pending), done, total, finished=True))
    sources.extend(by_hash.values())
    return sources


def unique_sources(tree, progress, *, video=False):
    return [group[-1] for group in source_groups(tree, progress, video=video)]


def print_estimate_header(tree, progress, unique_count, unique_bytes, *, video=False):
    progress.clear()
    for warning in tree.warnings:
        print(f"Warning: {warning}", file=sys.stderr)
    print_selected_sizes(tree.totals)
    if video:
        print("\nVideo stats:")
        files = tree.videos
        if len(files) != tree.totals.videos:
            print("Video sync is off. Previewing all albums.")
        count = quantity(len(files), "video")
    else:
        hint = ' (use "estimate --video" for video estimates)' if tree.totals.videos else ""
        print(f"\nPhoto stats{hint}:")
        files = tree.photos()
        count = quantity(tree.totals.photos, "photograph")
    albums = {path.parent for path, _ in files}
    print(f"{count} · {quantity(len(albums), 'album')} · {quantity(unique_count, 'unique original')}")
    kind = "video" if video else "photo"
    print(f"Unique {kind} originals: {byte_size(unique_bytes)} ({unique_bytes:,} bytes)", flush=True)


def sample_groups(ordered, sample_size):
    """Split an ordered population into at most sample_size nonempty bands."""
    count = min(len(ordered), sample_size)
    for index in range(count):
        start = index * len(ordered) // count
        end = (index + 1) * len(ordered) // count
        yield ordered[start:end]


def sample_bands(sources, sample_size):
    """Yield the middle photo and population of each equal-count file-size band."""
    ordered = sorted(sources, key=lambda item: (item[1].st_size, item[0]))
    for group in sample_groups(ordered, sample_size):
        yield group[len(group) // 2], len(group)


def cache_estimate(sources, bounds, sample_size, progress, *, display_size=None, formats=DEFAULT_CACHE_FORMATS):
    """Measure one representative per file-size band, weighted by band population."""
    count = min(len(sources), sample_size)
    totals = dict.fromkeys(formats, 0)
    if display_size:
        totals.update(upload_bytes=0, largest_upload=0)
    for index, ((path, stat), weight) in enumerate(sample_bands(sources, sample_size)):
        progress(ProgressEvent("Sampling", index, count, detail=path.name))
        try:
            source = path
            if display_size:
                # The server derives all variants from the uploaded JPEG.
                payload = display_copy(path, display_size)
                totals["upload_bytes"] += len(payload) * weight
                totals["largest_upload"] = max(totals["largest_upload"], len(payload))
                source = io.BytesIO(payload)
            with open_source(source) as original:
                display_edge = max(original.size) if display_size else None
                for bound in bounds:
                    needed = [fmt for fmt in formats if not reuse_display_jpeg(fmt, bound, display_edge)]
                    if not needed:
                        continue
                    with resize_variant(original, bound) as image:
                        for fmt in needed:
                            with encode_variant(image, fmt) as output:
                                totals[fmt] += output.getbuffer().nbytes * weight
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
    photos = tree.totals.photos
    originals = sum(stat.st_size for _, stat in sources)
    display_size = tree.site["max_size"] if tree.site.get("upload_mode") == "display" else None
    formats = cache_formats(tree.site)
    bounds = variant_bounds(tree.site)
    # A planning allowance for ordinary metadata and indexes, not a size limit.
    database = 1024 * 1024 + 4096 * (photos + len(tree.nodes))
    print_estimate_header(tree, progress, len(sources), originals)
    if photos > len(sources):
        saved = tree.totals.photo_bytes - originals
        label = "Duplicate original bytes" if display_size else "Space saved by deduplication"
        print(f"{label}: {byte_size(saved)}")
    if display_size:
        print(f"Display uploads: JPEG, longest edge up to {display_size} px. Keep a separate backup.", flush=True)
        if sources and not sample_size:
            print("Display storage requires sampling. Omit --sample 0 to estimate uploaded JPEGs.")
            return
        variants = cache_estimate(sources, bounds, sample_size, progress, display_size=display_size, formats=formats)
        progress.clear()
        stored = variants["upload_bytes"]
        largest = variants["largest_upload"]
        print(f"Estimated display JPEGs to store: {byte_size(stored)}")
    else:
        for path, stat in sources:
            if stat.st_size > MAX_UPLOAD_BYTES:
                print(
                    f"Warning: {path} exceeds the 128 MiB upload limit and is included in the estimate.",
                    file=sys.stderr,
                )
        stored = originals
        largest = max((stat.st_size for _, stat in sources), default=0)
    scratch = largest if largest > UPLOAD_SPOOL_BYTES else 0
    initial = stored + database + scratch
    print(f"SQLite allowance: {byte_size(database)}")
    print(f"Temporary upload space: {byte_size(scratch)}")
    print(f"Estimated space for first sync to an empty server: {byte_size(initial)}", flush=True)
    if not sample_size or not sources:
        print("On-demand image cache excluded.")
        return

    if not display_size:
        variants = cache_estimate(sources, bounds, sample_size, progress, formats=formats)
        progress.clear()
    count = min(sample_size, len(sources))
    print(f"\nOn-demand cache · sampled {count:,} of {quantity(len(sources), 'original')}")
    print("Image bounds in pixels: " + ", ".join(map(str, bounds)))
    if display_size and "jpeg" in formats:
        print("JPEGs that fit the requested size reuse the display upload and need no extra cache space.")
    for fmt in formats:
        print(f"Additional {CACHE_FORMATS[fmt]} cache: ~{byte_size(variants[fmt])}")
    full = stored + database + sum(variants[fmt] for fmt in formats)
    print(f"Stored sources, SQLite and all configured image sizes: ~{byte_size(full)}")
    print_suggested_capacity(full, scratch)
