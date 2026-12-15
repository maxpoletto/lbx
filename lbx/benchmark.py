"""Offline display upload benchmark using the production conversion path."""

import sys
import time

from .conversion import CPU_COUNT, DEFAULT_JOBS, convert_batch
from .estimate import sample_bands
from .images import DEFAULT_MAX_SIZE
from .library import hash_source, inventory, stamp
from .progress import ProgressEvent, byte_size
from .util import LBXError


def benchmark_library(root, credentials, sample_size, jobs, progress):
    if sample_size < 1:
        raise LBXError("--sample must be positive")
    tree = inventory(root, credentials, progress=progress)
    bound = tree.site["max_size"] or DEFAULT_MAX_SIZE
    sample = [item for item, _ in sample_bands(tree.photos(), sample_size)]
    count = len(sample)
    if not count:
        raise LBXError("No included photos to benchmark")
    progress.clear()
    for warning in tree.warnings:
        print(f"Warning: {warning}", file=sys.stderr)
    size = sum(stat.st_size for _, stat in sample)
    print(f"{count:,} photos · {byte_size(size)} · display JPEG up to {bound} px · {CPU_COUNT} CPUs", flush=True)

    # Take the hash pass separately. Every timed trial then does exactly what
    # sync does, including rechecking the master just before conversion.
    uploads = []
    read = 0
    start = time.perf_counter()
    for index, (path, stat) in enumerate(sample):
        progress(ProgressEvent("Reading", index, count, read, size, detail=path.name))
        try:
            entry = hash_source(path, stamp(stat))
        except (LBXError, OSError) as exc:
            raise LBXError(f"{path}: {exc}") from exc
        uploads.append((entry["hash"], path))
        read += stat.st_size
    elapsed = time.perf_counter() - start
    progress(ProgressEvent("Reading", count, count, size, size, finished=True))
    progress.clear()
    print(f"Read and hash  {elapsed:.2f} s · {byte_size(size / elapsed)}/s")
    print("Local conversions only. Later reads may use the OS cache.")
    print("Workers    Seconds    Photos/s    CPU cores    Speedup", flush=True)

    choices = jobs or [min(2, CPU_COUNT), DEFAULT_JOBS, min(6, CPU_COUNT)]
    rates = {}
    for workers in sorted({1, *(min(n, count) for n in choices)}):
        start = time.perf_counter()
        cpu = time.process_time()
        convert_batch(uploads, bound, workers, progress, phase=f"JPEG ×{workers}")
        cpu = time.process_time() - cpu
        elapsed = time.perf_counter() - start
        progress.clear()
        rates[workers] = count / elapsed
        speedup = rates[workers] / rates[1]
        print(f"{workers:7} {elapsed:10.2f} {rates[workers]:11.2f} {cpu / elapsed:12.2f} {speedup:9.2f}×", flush=True)

    threshold = max(rates.values()) * 0.95
    best = min(n for n, rate in rates.items() if rate >= threshold)
    print(f"Suggested for display uploads  --jobs {best}  (fewest workers within 5% of peak speed)")
