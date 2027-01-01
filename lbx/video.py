"""Video inspection and playback conversion on the master."""

import json
import math
import os
import subprocess
import sys
import tempfile
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction
from pathlib import Path

from .estimate import print_estimate_header, print_suggested_capacity, sample_groups, source_groups
from .library import inventory, stamp
from .progress import ProgressEvent, byte_size, duration, quantity
from .util import LBXError, canonical
from .video_settings import VIDEO_DEFAULTS, album_videos, playback_options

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
    taken: str | None = None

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
    created = video.get("tags", {}).get("creation_time") or container.get("tags", {}).get("creation_time")
    try:
        taken = datetime.fromisoformat(created).replace(tzinfo=None).isoformat(timespec="seconds")
    except (ValueError, TypeError):
        taken = None
    return Video(path, stat, seconds, width, height, video.get("codec_name", "unknown"), audio, fps, taken)


def probe(path, stat):
    fields = (
        "stream=codec_type,codec_name,width,height,avg_frame_rate,duration:"
        "stream_disposition=attached_pic:stream_side_data=rotation:stream_tags=creation_time:format=duration:format_tags=creation_time"
    )
    output = run_tool(
        ["ffprobe", "-v", "error", "-protocol_whitelist", "file", "-show_entries", fields, "-of", "json", str(path)],
        timeout=45,
    )
    if stamp(path.stat()) != stamp(stat):
        raise ClipError("File changed during inventory")
    return parse_probe(output, path, stat)


def scan_clip(path, stat, fields, entry):
    """Cache only source properties. Different entries may choose different posters."""
    cached = entry.get("video")
    if not (
        isinstance(cached, dict)
        and set(cached) == {"seconds", "width", "height", "codec", "audio", "fps", "taken"}
        and type(cached["seconds"]) is float
        and 0 < cached["seconds"] < math.inf
        and all(type(cached[k]) is int and cached[k] > 0 for k in ("width", "height"))
        and all(isinstance(cached[k], str) for k in ("codec", "audio"))
        and (cached["fps"] is None or type(cached["fps"]) is float and math.isfinite(cached["fps"]))
        and (cached["taken"] is None or isinstance(cached["taken"], str))
    ):
        clip = probe(path, stat)
        entry["video"] = {
            "seconds": clip.seconds,
            "width": clip.width,
            "height": clip.height,
            "audio": clip.audio,
            "codec": clip.codec,
            "fps": clip.fps,
            "taken": clip.taken,
        }
    details = entry["video"]
    seconds = details["seconds"]
    frame = fields.get("poster_time", seconds / 10)
    if frame >= seconds:
        raise ClipError(f"poster_time must be earlier than the end of the clip ({seconds:g} seconds)")
    return dict(details, poster_time=float(frame))


def counts(values, limit=None):
    groups = Counter(values)
    parts = [f"{name} ({count:,})" for name, count in groups.most_common(limit)]
    if limit and len(groups) > limit:
        parts.append(f"{len(groups) - limit} more sizes")
    return ", ".join(parts)


def backup_selected(policies):
    """A shared clip needs one backup if any of its albums requests one."""
    return any(settings["upload_mode"] == "original" for settings in policies)


def video_inventory(root, credentials, progress, *, verbose=False):
    tree = inventory(root, credentials, progress=progress, include_videos=True)
    albums_by_path = {tree.root / path: settings for path, settings in album_videos(tree.site, tree.nodes).items()}
    default_mode = tree.site.get("video", VIDEO_DEFAULTS)["upload_mode"]
    default_backup = default_mode == "original"
    override_sizes, override_albums = [], set()
    sources, profiles = [], {}
    for group in source_groups(tree, progress, video=True):
        path, stat = group[0]
        sources.append((path, stat))
        policies = {p.parent: albums_by_path.get(p.parent, VIDEO_DEFAULTS) for p, _ in group}
        profiles[path] = list(policies.values())
        if backup_selected(profiles[path]) != default_backup:
            override_sizes.append(stat.st_size)
            override_albums.update(
                album.relative_to(tree.root).as_posix()
                for album, settings in policies.items()
                if settings["upload_mode"] != default_mode
            )
    size = sum(stat.st_size for _, stat in sources)
    print_estimate_header(tree, progress, len(sources), size, video=True)
    if not sources:
        return [], []
    if override_sizes:
        label = "Display only" if default_backup else "Selected for backup"
        count = quantity(len(override_sizes), "unique original")
        albums = sorted(override_albums)
        detail = albums[0] if len(albums) == 1 else quantity(len(albums), "album")
        print(f"{label}: {count} ({byte_size(sum(override_sizes))}) · {detail}")
        if verbose and len(albums) > 1:
            for album in albums:
                print(f"  {album}")
    if verbose:
        print("File types: " + counts(p.suffix[1:].upper() for p, _ in sources))
        print(f"Largest original: {byte_size(max(s.st_size for _, s in sources))}", flush=True)

    clips, errors = [], []
    for index, (path, stat) in enumerate(sorted(sources)):
        progress(ProgressEvent("Probing", index, len(sources), detail=path.name))
        try:
            clips.append(probe(path, stat))
        except (ClipError, OSError) as exc:
            errors.append(f"{path}: {exc}")
    progress(ProgressEvent("Probing", len(sources), len(sources), finished=True))
    progress.clear()
    total_time = duration(round(sum(v.seconds for v in clips))) if clips else "unavailable"
    if errors:
        total_time += f" · read {len(clips):,} of {quantity(len(sources), 'original')}"
    print(f"Duration: {total_time}")
    if clips:
        print("Video codecs: " + counts(v.codec for v in clips))
        print("Audio codecs: " + counts(v.audio for v in clips))
        print("Resolutions: " + counts((v.resolution for v in clips), limit=8))
    if verbose and clips:
        print(f"Above 30 fps (0.1 tolerance): {sum((v.fps or 0) > 30.1 for v in clips):,}")
        for v in clips:
            fps = f"{v.fps:.2f} fps" if v.fps else "fps unknown"
            print(
                f"{v.path.relative_to(tree.root)}  {duration(round(v.seconds))}  {byte_size(v.stat.st_size)}  "
                f"{v.resolution}  {fps}  {v.codec}/{v.audio}"
            )
    return [(clip, profiles[clip.path]) for clip in clips], errors


@dataclass(frozen=True)
class VideoSample:
    clip: Video
    settings: dict
    group_seconds: float
    longest_seconds: float


def video_samples(jobs, count):
    """Group similar source resolutions and bitrates. Sample the midpoint in running time."""

    def order(job):
        clip, settings = job
        return (
            canonical(playback_options(settings)),
            clip.width * clip.height,
            clip.stat.st_size / clip.seconds,
            clip.path,
        )

    ordered = sorted(jobs, key=order)
    for group in sample_groups(ordered, count):
        seconds = sum(v.seconds for v, _ in group)
        midpoint = seconds / 2
        for v, settings in group:
            midpoint -= v.seconds
            if midpoint <= 0:
                yield VideoSample(v, settings, seconds, max(clip.seconds for clip, _ in group))
                break


def scale_filter(clip, settings):
    height = settings["max_resolution"]
    width = height * 16 // 9
    if clip.width < clip.height:
        width, height = height, width
    # A JPEG cannot rely on the player's pixel-aspect correction. Fit the
    # display aspect ratio (dar) inside the source and configured bounds.
    w, h = f"min(iw,{width})", f"min(ih,{height})"
    scale = f"min({w}/dar,{h})"
    return f"scale='max(2,2*trunc({scale}*dar/2))':'max(2,2*trunc({scale}/2))',setsar=1"


def ffmpeg_input(clip, start=0):
    command = ["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file"]
    if start:
        command.extend(["-ss", str(start)])
    command.extend(
        ["-i", str(clip.path), "-map", "0:V:0", "-map_metadata", "-1", "-map_metadata:s", "-1", "-map_chapters", "-1"]
    )
    return command


def poster(clip, settings, output, seconds):
    command = ffmpeg_input(clip, seconds)
    command.extend(["-frames:v", "1", "-vf", scale_filter(clip, settings), "-q:v", "2", "-update", "1", str(output)])
    run_tool(command, timeout=180)
    if not output.is_file() or not output.stat().st_size:
        raise ClipError(f"No frame at {seconds:g} s. Choose an earlier poster_time")


def run_conversion(command, on_time):
    # stderr may contain many warnings on old cameras. Drain progress on
    # stdout independently and always terminate the encoder on cancellation.
    try:
        with (
            tempfile.TemporaryFile() as errors,
            subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errors, text=True
            ) as process,
        ):
            try:
                for line in process.stdout:
                    key, _, value = line.strip().partition("=")
                    if on_time is not None and key == "out_time_us" and value.isdecimal():
                        on_time(int(value) / 1_000_000)
                if process.wait():
                    errors.seek(0)
                    raise ClipError(errors.read(500).decode(errors="replace").strip() or "Video conversion failed")
            finally:
                if process.poll() is None:
                    process.kill()
    except FileNotFoundError as exc:
        raise LBXError("Cannot find ffmpeg. Install FFmpeg on the master.") from exc


def convert(clip, settings, output, *, on_time=None, sample=False):
    seconds = clip.excerpt if sample else clip.seconds
    command = ffmpeg_input(clip, (clip.seconds - seconds) / 2)
    if sample:
        command.extend(["-t", str(seconds)])
    else:
        command.extend(["-progress", "pipe:1", "-nostats"])
    encoder = settings["encoder"]
    command.extend(["-map", "0:a:0?", "-vf", scale_filter(clip, settings), "-fpsmax", str(settings["max_fps"])])
    command.extend(["-pix_fmt", "yuv420p", "-c:v", encoder])
    if encoder == "libx264":
        command.extend(["-crf", str(settings["quality"]), "-preset", "medium"])
    else:
        command.extend(["-allow_sw", "0", "-b:v", "5M"])
    command.extend(["-c:a", "aac", "-ac", "2", "-b:a", "128k", "-movflags", "+faststart", str(output)])
    start = time.perf_counter()
    if sample:
        run_tool(command, timeout=180)
    else:
        run_conversion(command, on_time)
    elapsed = time.perf_counter() - start
    if stamp(clip.path.stat()) != stamp(clip.stat):
        raise ClipError("File changed while encoding")
    result = probe(output, output.stat())
    if result.codec != "h264" or result.seconds < seconds - min(2, seconds * 0.1):
        raise ClipError("Incomplete playback conversion")
    if clip.audio != "none" and result.audio != "aac":
        raise ClipError("Missing playback audio")
    return result.stat.st_size, elapsed


def encode_clip(clip, encoder, output, settings=VIDEO_DEFAULTS):
    """Time only the conversion. Validate the temporary MP4 before counting its bytes."""
    return convert(clip, dict(settings, encoder=encoder), output, sample=True)


def measure(samples, progress, override=None, *, show_speed):
    playback = largest = seconds = elapsed = projected = 0
    label = override or " + ".join(sorted({s.settings["encoder"] for s in samples}))
    for index, sample in enumerate(samples):
        clip, settings = sample.clip, sample.settings
        encoder = override or settings["encoder"]
        progress(ProgressEvent(label, index, len(samples), detail=clip.path.name))
        try:
            with tempfile.TemporaryDirectory(prefix="lbx-video-") as work:
                size, runtime = encode_clip(clip, encoder, Path(work) / "sample.mp4", settings)
        except (ClipError, OSError) as exc:
            raise ClipError(f"{clip.path}: {exc}") from exc
        rate = size / clip.excerpt
        playback += rate * sample.group_seconds
        largest = max(largest, rate * sample.longest_seconds)
        seconds += clip.excerpt
        elapsed += runtime
        projected += runtime * sample.group_seconds / clip.excerpt
    progress(ProgressEvent(label, len(samples), len(samples), finished=True))
    progress.clear()
    if show_speed:
        print(f"{label} sample · {seconds:.1f} s of video in {elapsed:.2f} s · {seconds / elapsed:.2f}× real time")
    print(f"Estimated playback MP4s: ~{byte_size(playback)} ({round(playback):,} bytes)")
    print(f"Estimated serial conversion time: ~{duration(projected)}", flush=True)
    return playback, largest


def print_video_capacity(playback, largest_mp4, backup_sizes, *, layout):
    stored = playback + sum(backup_sizes)
    if backup_sizes:
        print(f"Playback and selected original backups: ~{byte_size(stored)} ({round(stored):,} bytes)")
    # The server stages one complete MP4 or original at a time, even with S3.
    scratch = max(largest_mp4, max(backup_sizes, default=0))
    print(f"Temporary upload space: ~{byte_size(scratch)}")
    print_suggested_capacity(stored, scratch, s3=stored if layout else 0)


def playback_trial(sources, sample_size, progress, *, benchmark, verbose, layout):
    jobs, profiles = [], {}
    backup_sizes = []
    for clip, policies in sources:
        if backup_selected(policies):
            backup_sizes.append(clip.stat.st_size)
        # Sync reuses a playback across albums with different backup policies.
        variants = {canonical(playback_options(settings)): settings for settings in policies}
        profiles.update(variants)
        jobs.extend((clip, settings) for settings in variants.values())

    samples = list(video_samples(jobs, sample_size))
    print(f"\nPlayback trial · sampled {len(samples):,} of {len(jobs):,} · up to {SAMPLE_SECONDS} s per video")
    if len(profiles) == 1:
        settings = next(iter(profiles.values()))
        encoder = "libx264" if benchmark else settings["encoder"]
        rate = f"CRF {settings['quality']}" if encoder == "libx264" else "VideoToolbox · 5 Mbps target"
        print(
            f"H.264 {rate} · up to {settings['max_resolution']}p, {settings['max_fps']} fps · AAC when present",
            flush=True,
        )
    else:
        print(f"H.264 · {len(profiles)} playback configurations · AAC when present", flush=True)

    def trial(encoder):
        playback, largest = measure(samples, progress, encoder, show_speed=benchmark or verbose)
        print_video_capacity(playback, largest, backup_sizes, layout=layout)

    trial("libx264" if benchmark else None)
    if benchmark and sys.platform == "darwin":
        print("\nVideoToolbox · 5 Mbps target · same clips, different quality settings", flush=True)
        try:
            trial("h264_videotoolbox")
        except ClipError as exc:
            progress.clear()
            print(f"VideoToolbox trial unavailable: {exc}", file=sys.stderr)
    print("Assumes all clips need conversion. Excludes JPEG previews and thumbnails.")


def plan_videos(root, credentials, sample_size, progress, *, benchmark=False, verbose=False, layout=None):
    if sample_size < 0 or (benchmark and not sample_size):
        raise LBXError("--sample must be positive for benchmarks and nonnegative for estimates")
    sources, errors = video_inventory(root, credentials, progress, verbose=verbose)
    if errors:
        print("Partial results. Duration, playback and capacity estimates cover only readable videos.")
        for error in errors:
            print(f"Warning: {error}", file=sys.stderr)
    if sources and sample_size:
        playback_trial(sources, sample_size, progress, benchmark=benchmark, verbose=verbose, layout=layout)
    if errors:
        raise LBXError(f"Could not inspect {quantity(len(errors), 'video')}")
