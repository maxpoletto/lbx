"""Prepare at most one video ahead of the network on the master."""

import hashlib
import os
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event, Lock
from urllib.parse import urlencode

from . import profiles, video, video_upload
from .library import stamp
from .progress import ProgressEvent
from .util import LBXError, is_digest
from .video_settings import album_videos, asset_keys


def video_jobs(snapshot, missing):
    """Group distinct requested outputs by original, including alternate posters."""
    if not missing:
        return {}
    policies = album_videos(snapshot["site"], snapshot["nodes"])
    pending = set(missing)
    jobs = {}
    for item in snapshot["media"]:
        if not pending:
            break
        if details := item.get("video"):
            master = item["source_hash"]
            settings = policies[item["album"]]
            for kind, key in asset_keys(master, settings, details["poster_time"]).items():
                if key in pending:
                    jobs.setdefault(master, []).append((kind, key, details, settings))
                    pending.remove(key)
    if pending:
        raise LBXError("Server requested an unknown video conversion")
    return jobs


def file_hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def playback_file(clip, settings, key, work, on_time):
    # Retain only completed MP4s awaiting acknowledgement. The filename
    # contains the expected digest so a damaged cache never gets uploaded.
    for cached in work.glob(f"{key}-*.mp4"):
        sha = cached.stem[len(key) + 1 :]
        if is_digest(sha) and not cached.is_symlink() and file_hash(cached) == sha:
            return sha, cached
    with tempfile.TemporaryDirectory(dir=work) as folder:
        output = Path(folder) / "playback.mp4"
        video.convert(clip, settings, output, on_time=on_time)
        sha = file_hash(output)
        cached = work / f"{key}-{sha}.mp4"
        os.replace(output, cached)
        return sha, cached


def prepare(path, master, requests, work, report):
    stat = path.stat()
    if file_hash(path) != master:
        raise LBXError("Video changed after scanning. Retry sync")
    outputs = []
    for kind, key, details, settings in requests:
        fields = details.copy()
        frame = fields.pop("poster_time")
        clip = video.Video(path, stat, **fields)
        if kind == "poster":
            report("JPEG preview")
            with tempfile.TemporaryDirectory(dir=work) as folder:
                image = Path(folder) / "poster.jpg"
                video.poster(clip, settings, image, frame)
                payload = image.read_bytes()
            outputs.append((kind, key, hashlib.sha256(payload).hexdigest(), payload))
        elif kind == "playback":
            report("Encoding")
            seconds = clip.seconds

            def on_time(t, seconds=seconds):
                report(f"Encoding {min(1, t / seconds):.0%}")

            outputs.append((kind, key, *playback_file(clip, settings, key, work, on_time)))
        else:
            outputs.append((kind, key, master, path))
    if stamp(path.stat()) != stamp(stat):
        raise LBXError("Video changed during conversion. Retry sync")
    return outputs


def send_file(client, sha, path, playback, report, cancelled):
    endpoint = f"videos/{sha}"
    offset = client.request("GET", endpoint)["offset"]
    size = path.stat().st_size
    if type(offset) is not int or not 0 <= offset <= size or not size:
        raise LBXError("Invalid video upload offset or size")
    with path.open("rb") as stream:
        stream.seek(offset)
        while not cancelled.is_set():
            report(f"Sending {offset / size:.0%}")
            chunk = stream.read(min(video_upload.CHUNK_BYTES, size - offset))
            if not chunk and offset != size:
                raise LBXError("Video changed during upload")
            params = {"size": size, "offset": offset}
            if playback:
                params["playback"] = playback
            response = client.request("PUT", endpoint + "?" + urlencode(params), raw=chunk)
            offset += len(chunk)
            if response.get("offset") != offset:
                raise LBXError("Unexpected video upload acknowledgement")
            if offset == size:
                if response.get("stored") != sha:
                    raise LBXError("Video upload incomplete")
                if playback:
                    path.unlink(missing_ok=True)
                return


def sync_videos(client, root, files, jobs, progress, verbose):
    work = profiles.private_path(root, "video-cache")
    work.mkdir(mode=0o700, exist_ok=True)
    cancelled = Event()
    lock = Lock()
    done = 0

    def report(path, action):
        with lock:
            progress(ProgressEvent("Videos", done, len(jobs), detail=f"{action} {path.name}"))

    def upload(path, outputs):
        nonlocal done
        try:
            for kind, key, sha, data in outputs:
                if cancelled.is_set():
                    return
                if kind == "poster":
                    client.request("PUT", f"sources/{sha}?poster={key}", raw=data)
                else:
                    playback = key if kind == "playback" else None
                    send_file(client, sha, data, playback, lambda action: report(path, action), cancelled)
            with lock:
                done += 1
        except (OSError, LBXError) as exc:
            raise LBXError(f"{path}: video upload failed: {exc}") from exc

    pending = None
    with ThreadPoolExecutor(max_workers=1) as network:
        try:
            for master, requests in jobs.items():
                path = files[master]
                if verbose:
                    with lock:
                        progress.clear()
                        print(f"Preparing video {path}", file=sys.stderr)
                try:
                    outputs = prepare(path, master, requests, work, lambda action, path=path: report(path, action))
                except (OSError, LBXError) as exc:
                    raise LBXError(f"{path}: {exc}") from exc
                if pending:
                    pending.result()
                pending = network.submit(upload, path, outputs)
            if pending:
                pending.result()
        finally:
            cancelled.set()
    progress(ProgressEvent("Videos", done, len(jobs), finished=True))
