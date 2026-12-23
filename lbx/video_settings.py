"""Video settings shared by the master and the server."""

from .util import LBXError, digest

VIDEO_DEFAULTS = {
    "upload_mode": "display",
    "max_resolution": 1080,
    "max_fps": 30,
    "encoder": "libx264",
    "quality": 22,
}


def video_settings(site):
    if "video" not in site:
        return None
    settings = site["video"]
    if not isinstance(settings, dict) or settings.keys() - VIDEO_DEFAULTS.keys():
        raise LBXError("Expected a video settings object with fields " + ", ".join(VIDEO_DEFAULTS))
    settings = VIDEO_DEFAULTS | settings
    if settings["upload_mode"] not in ("disabled", "original", "display"):
        raise LBXError("video.upload_mode must be disabled, display or original")
    if settings["encoder"] not in ("libx264", "h264_videotoolbox"):
        raise LBXError("video.encoder must be libx264 or h264_videotoolbox")
    for field, low, high in (("max_resolution", 144, 2160), ("max_fps", 1, 60), ("quality", 1, 51)):
        if type(settings[field]) is not int or not low <= settings[field] <= high:
            raise LBXError(f"video.{field} must be an integer between {low} and {high}")
    return None if settings["upload_mode"] == "disabled" else settings


def asset_keys(master, settings, poster_time):
    """Independent cache keys let edits reuse the other outputs."""
    playback = {k: v for k, v in settings.items() if k != "upload_mode"}
    if settings["encoder"] == "h264_videotoolbox":
        playback.pop("quality")
    keys = {
        "poster": digest(["poster-v1", master, settings["max_resolution"], poster_time]),
        "playback": digest(["playback-v1", master, playback]),
    }
    if settings["upload_mode"] == "original":
        keys["original"] = master
    return keys
