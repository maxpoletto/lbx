import io
import struct

import pytest
from PIL import Image, PngImagePlugin

from lbx import profiles
from lbx.captions import embedded_caption
from lbx.library import scan
from lbx.util import read_json, write_json


def jpeg(*, iptc=b"", xmp=b"", description="", title=""):
    """Small JPEG with a Photoshop APP13 resource, as used by IPTC exports."""
    exif = Image.Exif()
    if description:
        exif[270] = description
    if title:
        exif[40091] = (title + "\0").encode("utf-16-le")
    data = io.BytesIO()
    Image.new("RGB", (40, 30)).save(data, "JPEG", exif=exif, xmp=xmp)
    raw = data.getvalue()
    if iptc:
        resource = b"Photoshop 3.0\0" + b"8BIM\x04\x04\0\0" + struct.pack(">I", len(iptc)) + iptc
        raw = raw[:2] + b"\xff\xed" + struct.pack(">H", len(resource) + 2) + resource + raw[2:]
    return raw


def dataset(tag, data):
    return struct.pack(">BBBH", 0x1C, 2, tag, len(data)) + data


def test_iptc_caption_beats_title_and_description_without_pixel_decode(monkeypatch):
    caption = "Schächentaler Windgällen and Lidernen range."
    tags = b"\x1c\x01\x5a\x00\x03\x1b%G" + dataset(5, b"Title") + dataset(120, caption.encode())
    raw = jpeg(iptc=tags, description="Description", title="XPTitle")
    monkeypatch.setattr("PIL.JpegImagePlugin.JpegImageFile.load", lambda *_: pytest.fail("Decoded pixels"))
    assert embedded_caption(io.BytesIO(raw)) == caption


@pytest.mark.parametrize(
    "options,expected",
    [
        ({"iptc": dataset(120, b" Panixerpassh\xfctte.\0 ")}, "Panixerpasshütte."),
        ({"iptc": dataset(120, b" ") + dataset(120, b"Second caption")}, "Second caption"),
        ({"iptc": dataset(5, b"Hausstock")}, "Hausstock"),
        ({"description": "Muttenstock ridge.", "title": "Ridge"}, "Muttenstock ridge."),
        ({"title": "Tödi and Gross Düssi."}, "Tödi and Gross Düssi."),
        ({"description": " \t ", "iptc": dataset(120, b"\0")}, None),
        ({"iptc": b"broken", "xmp": b"<invalid", "title": "Fallback"}, "Fallback"),
        ({}, None),
    ],
)
def test_embedded_caption_fallbacks(options, expected):
    assert embedded_caption(io.BytesIO(jpeg(**options))) == expected


def test_xmp_prefers_default_translation_and_accepts_title_attribute():
    packet = b"""<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
      xmlns:dc="http://purl.org/dc/elements/1.1/">
      <rdf:Description dc:title="Summit">%s</rdf:Description></rdf:RDF>"""
    localized = b"""<dc:description><rdf:Alt>
      <rdf:li xml:lang="it">Vetta</rdf:li>
      <rdf:li xml:lang="x-default">Hausstock &amp; Ruchi</rdf:li>
    </rdf:Alt></dc:description>"""
    assert embedded_caption(io.BytesIO(jpeg(xmp=packet % localized))) == "Hausstock & Ruchi"
    assert embedded_caption(io.BytesIO(jpeg(xmp=packet % b""))) == "Summit"


def test_png_description_without_loading_pixels(monkeypatch):
    data = io.BytesIO()
    info = PngImagePlugin.PngInfo()
    info.add_itxt("Description", "Bös Fulen.")
    Image.new("RGB", (40, 30)).save(data, "PNG", pnginfo=info)
    monkeypatch.setattr(PngImagePlugin.PngImageFile, "load", lambda *_: pytest.fail("Decoded pixels"))
    assert embedded_caption(data) == "Bös Fulen."


def test_existing_library_picks_up_captions_without_rehash_or_reupload(library, deployed, monkeypatch):
    root, _, credentials = library
    app, repo, _ = deployed
    source = root / "trips/norway/IMG_01.jpg"
    source.write_bytes(jpeg(iptc=dataset(120, "Panixerpasshütte.".encode())))
    snapshot, files, _ = scan(root, credentials)
    item = next(m for m in snapshot["media"] if m["filename"] == source.name)
    assert item["title"] == source.stem
    assert item["caption"] == "Panixerpasshütte."

    # Reproduce the previous release's published filename and hash-only cache.
    item["caption"] = source.stem
    for h in repo.plan(snapshot)["missing"]:
        repo.upload(h, io.BytesIO(files[h].read_bytes()), files[h].stat().st_size)
    repo.commit(snapshot, 1)
    cache = profiles.cache_path(profiles.identity_id(root))
    entries = read_json(cache)
    for entry in entries.values():
        entry.pop("embedded_caption", None)
    write_json(cache, entries)
    old = cache.read_bytes()
    monkeypatch.setattr("lbx.library.hashlib.file_digest", lambda *_: pytest.fail("Rehashed a cached photo"))
    preview, _, _ = scan(root, credentials, cache=False)
    assert cache.read_bytes() == old
    events = []
    updated, _, _ = scan(root, credentials, progress=events.append)
    assert preview == updated
    assert any(e.phase == "Captions" and e.finished and e.completed == 2 for e in events)
    plan = repo.plan(updated)
    assert not plan["unchanged"] and not plan["missing"]
    repo.commit(updated, plan["revision"])
    client = app.test_client()
    page = "/trips/norway/IMG_01.jpg"
    search = "/_/search?q=panixerpass"
    assert "Panixerpasshütte." in client.get(page).get_data(as_text=True)
    assert b"IMG_01.jpg" in client.get(search).data

    # Both positive and negative lookups are cached. Overrides apply per reference.
    monkeypatch.setattr("lbx.library.embedded_caption", lambda *_: pytest.fail("Reread photo metadata"))
    assert repo.plan(scan(root, credentials)[0])["unchanged"]
    manifest = source.parent / "manifest.json"
    original = read_json(manifest)
    for caption in ("", {"en": "My caption", "it": "Didascalia"}):
        data = read_json(manifest)
        data["media"][source.name] = {"caption": caption}
        write_json(manifest, data)
        changed, _, _ = scan(root, credentials)
        repo.commit(changed, repo.state()["revision"])
        assert b"Panixerpass" not in client.get(page).data
        assert b"IMG_01.jpg" not in client.get(search).data
    assert b"Didascalia" in client.get(page + "?lang=it").data
    write_json(manifest, original)
    assert scan(root, credentials)[0] == updated
