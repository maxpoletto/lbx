"""Offline video planning. No video data enters the published photo snapshot."""

import json
import math
import os
import subprocess
import sys
import tempfile
import time
from collections import Counter
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from .estimate import sample_groups, unique_sources
from .images import MAX_UPLOAD_BYTES
from .library import inventory, stamp
from .progress import ProgressEvent, byte_size, duration
from .util import LBXError

SAMPLE_SECONDS = 10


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

    @property
    def excerpt(self):
        return min(self.seconds, SAMPLE_SECONDS)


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


def quantity(number, noun):
    return f"{number:,} {noun}" + ("" if number == 1 else "s")


def video_inventory(root, credentials, progress, *, verbose=False):
    tree = inventory(root, credentials, progress=progress, include_videos=True)
    sources = unique_sources(tree, progress, video=True)
    albums = {path.parent for path, _ in tree.videos}
    progress.clear()
    for warning in tree.warnings:
        print(f"Warning: {warning}", file=sys.stderr)
    print(
        f"Local inventory · {quantity(len(tree.videos), 'video')} · {quantity(len(albums), 'album')} · "
        f"{quantity(len(sources), 'unique original')}"
    )
    if not sources:
        return [], []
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
    print(f"Duration: {total_time} · probed {len(clips):,} of {quantity(len(sources), 'original')}")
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
    return clips, errors


def video_samples(clips, count):
    """Group similar source resolutions and bitrates. Sample the midpoint in running time."""
    ordered = sorted(clips, key=lambda v: (v.width * v.height, v.stat.st_size / v.seconds, v.path))
    for group in sample_groups(ordered, count):
        seconds = sum(v.seconds for v in group)
        midpoint = seconds / 2
        for v in group:
            midpoint -= v.seconds
            if midpoint <= 0:
                yield v, seconds
                break


def encode_clip(clip, encoder, output):
    """Time only the conversion. Validate the temporary MP4 before counting its bytes."""
    width, height = (1920, 1080) if clip.width >= clip.height else (1080, 1920)
    scale = f"scale='min(iw,{width})':'min(ih,{height})':force_original_aspect_ratio=decrease:force_divisible_by=2"
    command = ["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file"]
    if clip.seconds > clip.excerpt:
        command.extend(["-ss", str((clip.seconds - clip.excerpt) / 2)])
    command.extend(["-i", str(clip.path), "-t", str(clip.excerpt), "-map", "0:V:0", "-map", "0:a:0?"])
    command.extend(["-vf", scale, "-fpsmax", "30", "-pix_fmt", "yuv420p", "-c:v", encoder])
    if encoder == "libx264":
        command.extend(["-crf", "22", "-preset", "medium"])
    else:
        command.extend(["-allow_sw", "0", "-b:v", "5M"])
    command.extend(["-c:a", "aac", "-ac", "2", "-b:a", "128k", "-map_metadata", "-1", "-map_chapters", "-1"])
    command.extend(["-movflags", "+faststart", str(output)])
    start = time.perf_counter()
    run_tool(command, timeout=180)
    elapsed = time.perf_counter() - start
    if stamp(clip.path.stat()) != stamp(clip.stat):
        raise ClipError("File changed while encoding")
    result = probe(output, output.stat())
    if result.codec != "h264" or result.seconds < clip.excerpt * 0.9:
        raise ClipError("Incomplete playback sample")
    return result.stat.st_size, elapsed


def measure(samples, encoder, progress):
    playback = seconds = elapsed = projected = 0
    for index, (clip, weight) in enumerate(samples):
        progress(ProgressEvent(encoder, index, len(samples), detail=clip.path.name))
        try:
            with tempfile.TemporaryDirectory(prefix="lbx-video-") as work:
                size, runtime = encode_clip(clip, encoder, Path(work) / "sample.mp4")
        except (ClipError, OSError) as exc:
            raise ClipError(f"{clip.path}: {exc}") from exc
        playback += size * weight / clip.excerpt
        seconds += clip.excerpt
        elapsed += runtime
        projected += runtime * weight / clip.excerpt
    progress(ProgressEvent(encoder, len(samples), len(samples), finished=True))
    progress.clear()
    print(f"{encoder} · {seconds:.1f} s of video in {elapsed:.2f} s · {seconds / elapsed:.2f}× real time")
    print(f"Estimated playback MP4s: ~{byte_size(playback)} ({round(playback):,} bytes)")
    print(f"Estimated serial conversion time: ~{duration(projected)}", flush=True)
    return playback


def playback_trial(clips, sample_size, progress, benchmark):
    samples = list(video_samples(clips, sample_size))
    print(f"\nPlayback trial · sampled {len(samples):,} of {len(clips):,} · up to {SAMPLE_SECONDS} s per video")
    print("H.264 CRF 22 · up to 1080p, 30 fps · AAC when present", flush=True)
    playback = measure(samples, "libx264", progress)
    originals = sum(v.stat.st_size for v in clips)
    print(f"Originals plus separate playback MP4s: ~{byte_size(originals + playback)}")
    print("Assumes every video is converted. Excludes posters, photos and temporary space. No videos are synced.")
    if benchmark and sys.platform == "darwin":
        print("\nVideoToolbox · 5 Mbps target · same clips, different quality settings", flush=True)
        try:
            measure(samples, "h264_videotoolbox", progress)
        except ClipError as exc:
            progress.clear()
            print(f"VideoToolbox trial unavailable: {exc}", file=sys.stderr)


def plan_videos(root, credentials, sample_size, progress, *, benchmark=False, verbose=False):
    if sample_size < 0 or (benchmark and not sample_size):
        raise LBXError("--sample must be positive for benchmarks and nonnegative for estimates")
    clips, errors = video_inventory(root, credentials, progress, verbose=verbose)
    if errors:
        print("Partial results. Duration and playback projections cover only readable videos.")
        for error in errors:
            print(f"Warning: {error}", file=sys.stderr)
    if clips and sample_size:
        playback_trial(clips, sample_size, progress, benchmark)
    if errors:
        raise LBXError(f"Could not inspect {quantity(len(errors), 'video')}")
