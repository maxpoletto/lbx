"""Read authored captions and titles without decoding the photo for display."""

import struct
import warnings

from defusedxml import ElementTree
from PIL import ExifTags, Image, IptcImagePlugin

from .images import IMAGE_FORMATS


def _text(value):
    if isinstance(value, list):
        return next((text for part in value if (text := _text(part))), "")
    if isinstance(value, bytes):
        try:
            value = value.decode("utf-8-sig")
        except UnicodeDecodeError:
            # Many older IPTC exports use Western European encodings.
            value = value.decode("cp1252", errors="replace")
    if not isinstance(value, str):
        return ""
    return value.replace("\0", "").strip()[:4096]


def _xmp(packet):
    if not isinstance(packet, bytes) or len(packet) > 1024 * 1024:
        return "", ""
    try:
        root = ElementTree.fromstring(packet.rstrip(b"\0 "), forbid_dtd=True)
    except (ElementTree.ParseError, ValueError, LookupError):
        return "", ""

    # Dublin Core properties may be plain text, attributes or language alternatives.
    def field(name):
        tag = "{http://purl.org/dc/elements/1.1/}" + name
        for element in root.iter(tag):
            if text := _text(element.text):
                return text
            first = ""
            for item in element.iter("{http://www.w3.org/1999/02/22-rdf-syntax-ns#}li"):
                text = _text(item.text)
                if text and item.get("{http://www.w3.org/XML/1998/namespace}lang") == "x-default":
                    return text
                first = first or text
            if first:
                return first
        return next((text for item in root.iter() if (text := _text(item.get(tag)))), "")

    return field("description"), field("title")


def _exif(image):
    # PNG's getexif() would decode the entire image looking for trailing chunks.
    if image.format == "PNG" and "exif" not in image.info:
        return "", ""
    try:
        exif = image.getexif()
        description = exif.get(ExifTags.Base.ImageDescription)
        title = exif.get(ExifTags.Base.XPTitle)
    except (OSError, ValueError, SyntaxError, TypeError, IndexError, struct.error):
        return "", ""
    # Pillow treats EXIF ASCII as Latin-1. Some exporters write UTF-8 instead.
    if isinstance(description, str):
        description = description.encode("latin-1")
    if isinstance(title, (bytes, tuple)):
        title = bytes(title).decode("utf-16-le", errors="replace")
    return _text(description), _text(title)


def embedded_caption(stream):
    """Return None for missing or unreadable metadata. Upload validation is separate."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(stream, formats=IMAGE_FORMATS) as image:
                try:
                    iptc = IptcImagePlugin.getiptcinfo(image) or {}
                except (OSError, ValueError, SyntaxError, IndexError, struct.error):
                    iptc = {}
                if caption := _text(iptc.get((2, 120))):  # Caption-Abstract
                    return caption
                description, title = _xmp(image.info.get("xmp"))
                if description:
                    return description
                exif_description, xp_title = _exif(image)
                return (
                    exif_description
                    or _text(image.info.get("Description"))
                    or title
                    or _text(iptc.get((2, 5)))  # Object Name
                    or xp_title
                    or _text(image.info.get("Title"))
                    or None
                )
    except (
        OSError,
        ValueError,
        TypeError,
        SyntaxError,
        IndexError,
        struct.error,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ):
        return None
