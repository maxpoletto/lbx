"""Stage resumable owner uploads outside the published object store."""

import hashlib
import os
from contextlib import contextmanager

from .images import source_key
from .util import LBXError, is_digest

CHUNK_BYTES = 8 * 1024 * 1024


def stage_path(repository, sha):
    if not is_digest(sha):
        raise LBXError("Invalid video hash")
    return repository.data_dir / "uploads" / f"{sha}.part"


def uploaded_bytes(repository, sha):
    try:
        return stage_path(repository, sha).stat().st_size
    except FileNotFoundError:
        return 0


def check_mp4(stream, size):
    """Check the top-level layout. FFmpeg on the master validates the streams."""
    pos = 0
    movie = False
    while pos + 8 <= size:
        stream.seek(pos)
        length = int.from_bytes(stream.read(4), "big")
        kind = stream.read(4)
        if not pos and kind != b"ftyp":
            break
        header = 8
        if length == 1:
            length = int.from_bytes(stream.read(8), "big")
            header = 16
        if length < header or pos + length > size:
            break
        if kind == b"moov":
            movie = True
        if kind == b"mdat":
            if movie and length > header:
                return
            break
        pos += length
    raise LBXError("Expected a fast-start playback MP4")


@contextmanager
def locked_upload(path):
    # The server can have several WSGI workers. Only one can append to a
    # given file, including during the final object-store transfer.
    import fcntl

    from .db import Conflict

    path.parent.mkdir(mode=0o700, exist_ok=True)
    with path.open("a+b") as stage:
        try:
            fcntl.flock(stage, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Conflict("Another sync is uploading this video") from exc
        if not path.exists() or not os.path.samestat(os.fstat(stage.fileno()), path.stat()):
            raise Conflict("The video upload has completed. Retry sync")
        yield stage


def accept_chunk(repository, sha, payload, *, offset, size, playback):
    from .db import Conflict

    if playback is not None and not is_digest(playback):
        raise LBXError("Invalid playback key")
    if offset is None or size is None or not 0 <= offset <= size or not 0 < size < 2**63:
        raise LBXError("Invalid video upload size or offset")
    end = offset + len(payload)
    if end > size or len(payload) > CHUNK_BYTES or (not payload and end < size):
        raise LBXError("Invalid video chunk length")
    path = stage_path(repository, sha)
    with locked_upload(path) as stage:
        if stage.tell() != offset:
            raise Conflict("Video upload offset changed. Retry sync")
        stage.write(payload)
        stage.flush()
        if end < size:
            return {"offset": end}
        stage.seek(0)
        try:
            if hashlib.file_digest(stage, "sha256").hexdigest() != sha:
                raise LBXError("Video upload hash does not match its contents")
            if playback:
                check_mp4(stage, size)
        except LBXError:
            path.unlink()
            raise
        # Some S3 clients close their input. Keep the locked descriptor open.
        with path.open("rb") as source:
            repository.storage.put(source_key(sha), source)
        with repository.connect() as db:
            repository.record_source(db, sha, size, {"video": True}, playback=playback)
        path.unlink()
    return {"stored": sha, "offset": end}
