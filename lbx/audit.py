"""Inspect local server storage against the last published snapshot."""

import json
import os
import re
import sys
from collections import Counter
from pathlib import Path

from .db import published_catalog
from .images import cache_formats, reuse_display_jpeg, source_key, stored_display_edge, variant_bounds
from .progress import ProgressDisplay, ProgressEvent, byte_size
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


def disk_objects(root):
    """Only recognize regular files in LBX's current object layout."""
    sources = root / "sources"
    variants = root / "variants/v1"
    for directory in (root, sources, variants.parent, variants):
        if directory.is_symlink():
            raise LBXError(f"Cannot audit a symlinked object directory: {directory}")
    for shard, entry in object_files(sources, "[0-9a-f]{2}"):
        if is_digest(entry.name) and entry.name.startswith(shard):
            yield entry, entry.name, None
    for sha, entry in object_files(variants, "[0-9a-f]{64}"):
        match = re.fullmatch(r"([1-9][0-9]{0,4})\.(jpeg|webp)", entry.name)
        if match:
            yield entry, sha, (int(match[1]), match[2])


def audit(data, *, purge=False, include_sources=False, verbose=False):
    if os.getenv("LBX_S3_BUCKET"):
        raise LBXError("Audit supports filesystem storage only. S3 objects were not inspected.")
    root = data / "objects"
    with published_catalog(data, writable=purge) as (db, state):
        site = json.loads(state["site"])
        formats, bounds = cache_formats(site), variant_bounds(site)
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
        expected, edges = {}, {}
        for sha, size, metadata in db.execute("SELECT hash,byte_size,metadata FROM sources"):
            expected[sha] = size
            if sha in images:
                edges[sha] = stored_display_edge(site, metadata)
        if protected - expected.keys():
            raise LBXError("The database has media without source records. Repair the library before purging.")

        counts, sizes = Counter(), Counter()
        missing = protected.copy()
        unused = expected.keys() - protected
        unused_without_file = unused.copy()
        wrong_size, selected = [], []
        with ProgressDisplay(compact=True, enabled=not verbose) as progress:
            for entry, sha, variant in disk_objects(root):
                size = entry.stat(follow_symlinks=False).st_size
                if variant:
                    bound, fmt = variant
                    needed = sha in images and fmt in formats and bound in bounds
                    if needed and not reuse_display_jpeg(fmt, bound, edges[sha]):
                        group = "Current cache"
                    else:
                        group = "Obsolete cache"
                elif sha in protected:
                    missing.remove(sha)
                    if size != expected[sha]:
                        wrong_size.append(sha)
                    group = "Live uploads" if sha in live else "Trash uploads"
                elif sha in expected:
                    unused_without_file.remove(sha)
                    group = "Unused uploads"
                else:
                    group = "Untracked uploads"
                counts[group] += 1
                sizes[group] += size
                if group == "Obsolete cache" or (include_sources and group == "Unused uploads"):
                    selected.append(Path(entry.path))
                if verbose and group not in ("Live uploads", "Current cache"):
                    print(f"{group}  {byte_size(size):>11}  {Path(entry.path).relative_to(root)}")
                progress(ProgressEvent("Checking", counts.total(), bytes_done=sizes.total()))

        print(f"Server revision {state['revision']} · {root}")
        print(f"{'Category':<18} {'Files':>8}  {'Size':>11}")
        for group in (
            "Live uploads",
            "Trash uploads",
            "Current cache",
            "Obsolete cache",
            "Unused uploads",
            "Untracked uploads",
        ):
            print(f"{group:<18} {counts[group]:>8,}  {byte_size(sizes[group]):>11}")
        if unused_without_file:
            print(f"Unused upload records without files: {len(unused_without_file):,}")
            if verbose:
                for sha in sorted(unused_without_file):
                    print(f"  {source_key(sha)}")
        if counts["Untracked uploads"]:
            print("Untracked uploads have no database record and are always preserved.")
        if (counts["Unused uploads"] or unused_without_file) and not include_sources:
            print("Unused uploads are preserved. Review --include-sources before deleting possible originals.")
        for sha in sorted(missing):
            print(f"Missing upload: {source_key(sha)}", file=sys.stderr)
        for sha in sorted(wrong_size):
            print(f"Wrong upload size: {source_key(sha)}", file=sys.stderr)
        if missing or wrong_size:
            raise LBXError("Live or trash uploads need repair. No files were removed.")

        total = sizes["Obsolete cache"] + (sizes["Unused uploads"] if include_sources else 0)
        file_count = len(selected)
        summary = f"{file_count:,} file{'s' if file_count != 1 else ''} ({byte_size(total)})"
        if include_sources and unused_without_file:
            stale = len(unused_without_file)
            summary += f" and {stale:,} stale database record{'s' if stale != 1 else ''}"
        if not purge:
            print(f"Would remove {summary}. Preview only.")
            if selected or (include_sources and unused_without_file):
                print("Add --purge to apply this selection.")
            return
        with ProgressDisplay(compact=True) as progress:
            for index, path in enumerate(selected):
                progress(ProgressEvent("Purging", index, len(selected)))
                path.unlink()
        if include_sources:
            # Also retire mappings for files already absent after an interrupted purge.
            db.execute("CREATE TEMP TABLE unused(hash TEXT PRIMARY KEY)")
            db.executemany("INSERT INTO unused VALUES(?)", ((sha,) for sha in unused))
            db.execute("DELETE FROM display_sources WHERE source_hash IN (SELECT hash FROM unused)")
            db.execute("DELETE FROM sources WHERE hash IN (SELECT hash FROM unused)")
    print(f"Removed {summary}.")
