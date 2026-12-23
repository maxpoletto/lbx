"""Offline video planning. No video data enters the published photo snapshot."""

import json
import math
import os
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from .estimate import unique_sources
from .images import MAX_UPLOAD_BYTES
from .library import inventory, stamp
from .progress import ProgressEvent, byte_size, duration
from .util import LBXError


@dataclass(frozen=True)
class Video:
    path: Path
    stat: os.stat_result
    seconds: float
    width: int
    height: int
    codec: str
    audio: str
    fps: float | None

    @property
    def resolution(self):
        return f"{self.width}×{self.height}"


class ClipError(LBXError):
    """One unreadable file need not stop the entire inventory."""


def run_tool(command, *, timeout):
    tool = command[0]
    try:
        result = subprocess.run(
            command,
            check=False,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise LBXError(f"Cannot find {tool}. Install FFmpeg and make sure {tool} is on PATH.") from exc
    except subprocess.TimeoutExpired as exc:
        raise ClipError(f"{tool} timed out after {timeout} seconds") from exc
    if result.returncode:
        message = " ".join(result.stderr.split())[:300]
        raise ClipError(message or f"{tool} exited with status {result.returncode}")
    return result.stdout


def clip_duration(*values):
    for value in values:
        try:
            seconds = float(value)
        except (ValueError, TypeError):
            continue
        if math.isfinite(seconds) and seconds > 0:
            return seconds
    raise ClipError("No usable video duration")


def parse_probe(output, path, stat):
    try:
        data = json.loads(output)
        streams = data.get("streams", [])
        video = next(
            s for s in streams if s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic")
        )
        audio = next((s.get("codec_name", "unknown") for s in streams if s["codec_type"] == "audio"), "none")
        width, height = int(video["width"]), int(video["height"])
        rotation = next((s["rotation"] for s in video.get("side_data_list", []) if "rotation" in s), 0)
        if int(rotation) % 180 == 90:
            width, height = height, width
        if min(width, height) <= 0:
            raise ValueError
        container = data.get("format", {})
    except (ValueError, TypeError, KeyError, StopIteration, AttributeError, OverflowError) as exc:
        raise ClipError("No usable video stream or dimensions") from exc
    seconds = clip_duration(video.get("duration"), container.get("duration"))
    try:
        fps = float(Fraction(video.get("avg_frame_rate", "0/0")))
    except (ZeroDivisionError, ValueError, TypeError, OverflowError):
        fps = None
    return Video(path, stat, seconds, width, height, video.get("codec_name", "unknown"), audio, fps)


def probe(path, stat):
    fields = (
        "stream=codec_type,codec_name,width,height,avg_frame_rate,duration:"
        "stream_disposition=attached_pic:stream_side_data=rotation:format=duration"
    )
    output = run_tool(
        ["ffprobe", "-v", "error", "-protocol_whitelist", "file", "-show_entries", fields, "-of", "json", str(path)],
        timeout=45,
    )
    if stamp(path.stat()) != stamp(stat):
        raise ClipError("File changed during inventory")
    return parse_probe(output, path, stat)


def counts(values, limit=None):
    groups = Counter(values)
    parts = [f"{name} ({count:,})" for name, count in groups.most_common(limit)]
    if limit and len(groups) > limit:
        parts.append(f"{len(groups) - limit} more sizes")
    return ", ".join(parts)


def video_inventory(root, credentials, progress, *, verbose=False):
    tree = inventory(root, credentials, progress=progress, include_videos=True)
    sources = unique_sources(tree, progress, video=True)
    albums = {path.parent for path, _ in tree.videos}
    progress.clear()
    for warning in tree.warnings:
        print(f"Warning: {warning}", file=sys.stderr)
    print(f"Local inventory · {len(tree.videos):,} videos · {len(albums):,} albums · {len(sources):,} unique originals")
    if not sources:
        return []
    size = sum(stat.st_size for _, stat in sources)
    print(f"Video originals: {byte_size(size)} ({size:,} bytes)")
    print("File types: " + counts(p.suffix[1:].upper() for p, _ in sources))
    print(
        f"Largest: {byte_size(max(s.st_size for _, s in sources))} · "
        f"above the 128 MiB photo upload limit: {sum(s.st_size > MAX_UPLOAD_BYTES for _, s in sources):,}",
        flush=True,
    )

    clips, errors = [], []
    for index, (path, stat) in enumerate(sorted(sources)):
        progress(ProgressEvent("Probing", index, len(sources), detail=path.name))
        try:
            clips.append(probe(path, stat))
        except (ClipError, OSError) as exc:
            errors.append(f"{path}: {exc}")
    progress(ProgressEvent("Probing", len(sources), len(sources), finished=True))
    progress.clear()
    total_time = duration(round(sum(v.seconds for v in clips)))
    print(f"Duration: {total_time} · {len(clips):,} of {len(sources):,} originals probed")
    if clips:
        print("Video codecs: " + counts(v.codec for v in clips))
        print("Audio codecs: " + counts(v.audio for v in clips))
        print("Resolutions: " + counts((v.resolution for v in clips), limit=8))
        print(f"Above 30 fps: {sum((v.fps or 0) > 30 for v in clips):,}")
        if verbose:
            for v in clips:
                fps = f"{v.fps:.2f} fps" if v.fps else "fps unknown"
                print(
                    f"{v.path.relative_to(tree.root)}  {duration(round(v.seconds))}  {byte_size(v.stat.st_size)}  "
                    f"{v.resolution}  {fps}  {v.codec}/{v.audio}"
                )
    if errors:
        raise LBXError(f"Could not inspect {len(errors):,} videos:\n" + "\n".join(errors))
    return clips
