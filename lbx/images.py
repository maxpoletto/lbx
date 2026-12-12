import io
import warnings
from datetime import datetime

from PIL import Image, ImageOps, UnidentifiedImageError

from .util import LBXError

SIZES = {"thumb": 480, "small": 800, "medium": 1600, "large": 2400, "original": 20000}
Image.MAX_IMAGE_PIXELS = 60_000_000


def source_key(source_hash):
    return f"sources/{source_hash[:2]}/{source_hash}"


def inspect_image(stream):
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(stream) as image:
                if image.format not in {"JPEG", "PNG", "WEBP", "TIFF"}:
                    raise LBXError("Supported formats: JPEG, PNG, WebP, TIFF")
                if getattr(image, "n_frames", 1) != 1:
                    raise LBXError("Animated and multi-page images are not supported")
                exif = image.getexif()
                # EXIF sub-IFD contains camera settings on most JPEGs.
                try:
                    settings = {**exif, **exif.get_ifd(0x8769)}
                except (KeyError, TypeError, SyntaxError):
                    settings = dict(exif)
                width, height = image.size
                if exif.get(274) in (5, 6, 7, 8):
                    width, height = height, width
                taken = None
                raw_taken = settings.get(36867) or settings.get(306)
                if isinstance(raw_taken, str):
                    try:
                        taken = datetime.strptime(raw_taken.strip("\x00"), "%Y:%m:%d %H:%M:%S").isoformat()
                    except ValueError:
                        pass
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
                return result
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError,
            Image.DecompressionBombWarning, ValueError) as exc:
        raise LBXError(f"Cannot decode image: {exc}") from exc


def variant(storage, source_hash, *, size, fmt, cap):
    bound = min(SIZES[size], cap or 20000)
    key = f"variants/v1/{source_hash}/{bound}.{fmt}"
    if not storage.exists(key):
        with storage.open(source_key(source_hash)) as raw, Image.open(raw) as original:
            image = ImageOps.exif_transpose(original)
            image.thumbnail((bound, bound), Image.Resampling.LANCZOS)
            # Flatten transparency against the same warm paper used by the gallery.
            if image.mode in ("RGBA", "LA") or "transparency" in image.info:
                rgba = image.convert("RGBA")
                image = Image.new("RGB", rgba.size, (246, 245, 241))
                image.paste(rgba, mask=rgba.getchannel("A"))
            else:
                image = image.convert("RGB")
            out = io.BytesIO()
            image.save(out, format="WEBP" if fmt == "webp" else "JPEG", quality=86,
                       **({"progressive": True} if fmt == "jpeg" else {}))
            out.seek(0)
            storage.put(key, out)
    return key
