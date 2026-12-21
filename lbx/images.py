import hashlib
import io
import json
import re
import warnings
from contextlib import contextmanager, suppress
from datetime import datetime
from threading import Lock

from PIL import Image, ImageOps, UnidentifiedImageError

from .util import LBXError

IMAGE_FORMATS = ("JPEG", "PNG", "WEBP", "TIFF")
CACHE_FORMATS = {"jpeg": "JPEG", "webp": "WebP"}
DEFAULT_CACHE_FORMATS = ("jpeg",)
DEFAULT_MAX_SIZE = 2400
MAX_SIZE_LIMIT = 20000
SIZES = {"thumb": 480, "small": 800, "medium": 1600, "large": DEFAULT_MAX_SIZE, "original": MAX_SIZE_LIMIT}
MAX_UPLOAD_BYTES = 128 * 1024 * 1024
UPLOAD_SPOOL_BYTES = 8 * 1024 * 1024
Image.MAX_IMAGE_PIXELS = 60_000_000
_open_lock = Lock()


def cache_formats(site):
    return site.get("cache_formats", DEFAULT_CACHE_FORMATS)


def source_key(source_hash):
    return f"sources/{source_hash[:2]}/{source_hash}"


def open_image(stream, *, formats=None):
    # Python 3.11–3.13 share the warnings filter across threads. Keep this
    # scope to the header check so pixel decoding and resizing can overlap.
    with _open_lock, warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        return Image.open(stream, formats=formats)


@contextmanager
def open_source(stream):
    try:
        with open_image(stream) as image:
            if image.format not in IMAGE_FORMATS:
                raise LBXError("Supported formats: " + ", ".join(IMAGE_FORMATS))
            if getattr(image, "n_frames", 1) != 1:
                raise LBXError("Animated and multi-page images are not supported")
            yield image
    except LBXError:
        raise
    except (
        UnidentifiedImageError,
        OSError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
        ValueError,
    ) as exc:
        raise LBXError(f"Cannot decode image: {exc}") from exc


def exif_settings(image):
    # Camera settings on most JPEGs live in the EXIF sub-IFD.
    exif = image.getexif()
    try:
        return {**exif, **exif.get_ifd(0x8769)}
    except (KeyError, TypeError, SyntaxError):
        return dict(exif)


def inspect_image(stream, *, display_size=None, on_decoded=None):
    with open_source(stream) as image:
        if display_size is not None and (image.format != "JPEG" or max(image.size) > display_size):
            raise LBXError("Expected a display JPEG within max_size")
        settings = exif_settings(image)
        width, height = image.size
        if settings.get(274) in (5, 6, 7, 8):
            width, height = height, width
        taken = None
        raw_taken = settings.get(36867) or settings.get(306)
        if isinstance(raw_taken, str):
            with suppress(ValueError):
                taken = datetime.strptime(raw_taken.strip("\x00"), "%Y:%m:%d %H:%M:%S").isoformat()
        result = {"width": width, "height": height, "taken": taken}
        for name, tag in (("camera", 272), ("lens", 42036), ("iso", 34855)):
            value = settings.get(tag)
            if value is not None:
                result[name] = str(value).strip("\x00")[:200]
        for name, tag in (("aperture", 33437), ("exposure", 33434), ("focal_length", 37386)):
            try:
                value = float(settings[tag])
                if 0 < value < 1_000_000:
                    result[name] = value
            except (KeyError, TypeError, ValueError, ZeroDivisionError):
                pass
        image.load()  # Validate compressed pixels before accepting an upload.
        if on_decoded:
            on_decoded(image)
        return result


def variant_bound(size, cap):
    return min(SIZES[size], cap or SIZES["original"])


def variant_bounds(site):
    return sorted({variant_bound(size, site.get("max_size", 0)) for size in SIZES})


def stored_display_edge(site, metadata):
    if site.get("upload_mode") == "display":
        dimensions = json.loads(metadata)
        return max(dimensions["width"], dimensions["height"])
    return None


def resize_variant(original, bound, *, in_place=False):
    # A sync or a cache miss needs just one size. Avoid a second full-resolution
    # buffer per worker. The estimator keeps the original for subsequent sizes.
    if in_place:
        ImageOps.exif_transpose(original, in_place=True)
        image = original
    else:
        image = ImageOps.exif_transpose(original)
    image.thumbnail((bound, bound), Image.Resampling.LANCZOS)
    # Flatten transparency against the same warm paper used by the gallery.
    if image.mode in ("RGBA", "LA") or "transparency" in image.info:
        rgba = image.convert("RGBA")
        image = Image.new("RGB", rgba.size, (246, 245, 241))
        image.paste(rgba, mask=rgba.getchannel("A"))
        return image
    return image if image.mode == "RGB" else image.convert("RGB")


def display_copy(stream, bound):
    """Make a bounded source for the server, keeping only gallery EXIF fields."""
    with open_source(stream) as original:
        tags = exif_settings(original)
        # Rebuild EXIF from scratch. Never copy GPS, embedded previews, maker
        # notes, orientation (already applied), or arbitrary comments.
        selected = Image.Exif()
        for tag in (272, 306, 36867, 42036, 34855, 33437, 33434, 37386):
            if tag in tags:
                selected[tag] = tags[tag]
        with resize_variant(original, bound, in_place=True) as image:
            image.info.clear()
            output = io.BytesIO()
            image.save(output, format="JPEG", quality=92, exif=selected)
            return output.getvalue()


def display_upload(path, master_hash, bound):
    # The server can verify the JPEG but cannot check the master it never sees.
    before = path.stat()
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != master_hash:
            raise LBXError("Master changed after scanning, retry sync")
        stream.seek(0)
        data = display_copy(stream, bound)
    if path.stat().st_ctime_ns != before.st_ctime_ns:
        raise LBXError("Master changed during conversion, retry sync")
    if len(data) > MAX_UPLOAD_BYTES:
        raise LBXError("Display JPEG exceeds the 128 MiB upload limit")
    return hashlib.sha256(data).hexdigest(), data


def encode_variant(image, fmt):
    image.info.clear()
    out = io.BytesIO()
    image.save(
        out, format="WEBP" if fmt == "webp" else "JPEG", quality=86, **({"progressive": True} if fmt == "jpeg" else {})
    )
    out.seek(0)
    return out


def reuse_display_jpeg(fmt, bound, display_edge):
    return fmt == "jpeg" and display_edge is not None and display_edge <= bound


def display_pixels(data):
    """Keep the compressed pixels of LBX's single-scan baseline JPEGs.

    Copy only coding tables, the frame, and the scan. Skip APP segments
    (including EXIF, XMP and IPTC), comments and any bytes after EOI.
    Other encodings fall back to the regular image renderer.
    """
    if not data.startswith(b"\xff\xd8"):
        return None
    parts = [b"\xff\xd8"]
    pos = 2
    while pos + 4 <= len(data) and data[pos] == 0xFF:
        marker = data[pos + 1]
        length = int.from_bytes(data[pos + 2 : pos + 4], "big")
        end = pos + 2 + length
        if length < 2 or end > len(data):
            return None
        if marker == 0xDA:  # Start of scan. Escaped FF bytes are FF 00.
            stop = re.compile(b"\xff[^\x00]").search(data, end)
            if not stop or stop.group() != b"\xff\xd9":
                return None
            parts.append(data[pos : stop.end()])
            return b"".join(parts)
        if marker in (0xC0, 0xC4, 0xDB):  # Baseline frame, Huffman and quantization tables.
            parts.append(data[pos:end])
        elif not (0xE0 <= marker <= 0xEF or marker == 0xFE):
            return None
        pos = end
    return None


def variant_key(source_hash, bound, fmt):
    return f"variants/v1/{source_hash}/{bound}.{fmt}"


def render_variant(raw, original, bound, fmt, *, reuse, in_place):
    if reuse and max(original.size) <= bound and original.getexif().get(274, 1) == 1:
        raw.seek(0)
        if cleaned := display_pixels(raw.read()):
            return cleaned
    with resize_variant(original, bound, in_place=in_place) as image, encode_variant(image, fmt) as payload:
        return payload.getvalue()


def prepare_local_variants(storage, source_hash, raw, image, site, *, display):
    """Render each local size from the upload while its pixels are still available."""
    edge = max(image.size) if display else None
    for bound in variant_bounds(site):
        target = storage.variant_store(bound)
        if target is storage:
            continue
        for fmt in cache_formats(site):
            key = variant_key(source_hash, bound, fmt)
            if target.exists(key):
                continue
            reuse = reuse_display_jpeg(fmt, bound, edge)
            data = render_variant(raw, image, bound, fmt, reuse=reuse, in_place=False)
            with io.BytesIO(data) as payload:
                target.put(key, payload)


def variant(storage, source_hash, *, size, fmt, cap, display_edge=None):
    """Read the local cache, then the configured store, then render on a miss."""
    bound = variant_bound(size, cap)
    target = storage.variant_store(bound)
    reuse = reuse_display_jpeg(fmt, bound, display_edge)
    key = variant_key(source_hash, bound, fmt)
    cache_key = f"display/v1/{source_hash}" if reuse else key
    if target.cache:
        data = target.cache.get(cache_key)
        if data is not None:
            return data

    # A display upload can serve as its own large JPEG. Keep a local copy
    # when this size belongs on disk and its source lives in the bucket.
    persist = not reuse or target is not storage
    data = None
    if persist:
        try:
            with target.open(key) as cached:
                data = cached.read()
        except FileNotFoundError:
            pass
    if data is None:
        with storage.open(source_key(source_hash)) as raw, open_source(raw) as original:
            data = render_variant(raw, original, bound, fmt, reuse=reuse, in_place=True)
        if persist:
            with io.BytesIO(data) as payload:
                target.put(key, payload)
    if target.cache:
        target.cache.put(cache_key, data)
    return data
