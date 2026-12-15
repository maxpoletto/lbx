"""Bounded display JPEG conversion on the master machine."""

import os
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from itertools import islice

from .images import display_upload
from .progress import ProgressEvent
from .util import LBXError

# A decoded photo can take hundreds of MiB. Leave room for the gallery and OS.
CPU_COUNT = getattr(os, "process_cpu_count", os.cpu_count)() or 1
DEFAULT_JOBS = min(4, CPU_COUNT)


def convert_batch(uploads, bound, jobs, progress, *, phase, on_ready=None):
    """Convert locally and consume JPEGs on the calling thread, one at a time."""
    if not uploads:
        return 0
    completed = total_bytes = 0
    jobs = min(jobs, len(uploads))

    def convert(master, path):
        try:
            return display_upload(path, master, bound)
        except (LBXError, OSError) as exc:
            raise LBXError(f"{path}: {exc}") from exc

    def accept(master, path, result):
        nonlocal completed, total_bytes
        sha, payload = result
        if on_ready:
            progress(ProgressEvent(phase, completed, len(uploads), total_bytes, detail=path.name))
            on_ready(master, path, sha, payload)
        total_bytes += len(payload)
        completed += 1
        if completed < len(uploads):
            progress(ProgressEvent(phase, completed, len(uploads), total_bytes, detail=path.name))

    progress(ProgressEvent(phase, 0, len(uploads), detail=uploads[0][1].name))
    if jobs == 1:
        for master, path in uploads:
            accept(master, path, convert(master, path))
    else:
        # Executor.map queues an entire library on Python <3.14. Keep at most
        # one pending conversion per worker, even if uploads are much slower.
        remaining = iter(uploads)
        with ThreadPoolExecutor(max_workers=jobs, thread_name_prefix="lbx") as pool:
            pending = {pool.submit(convert, *item): item for item in islice(remaining, jobs)}
            while pending:
                ready, _ = wait(pending, return_when=FIRST_COMPLETED)
                while ready:
                    future = ready.pop()
                    master, path = pending.pop(future)
                    accept(master, path, future.result())
                    if item := next(remaining, None):
                        pending[pool.submit(convert, *item)] = item
    progress(ProgressEvent(phase, completed, len(uploads), total_bytes, finished=True))
    return total_bytes
