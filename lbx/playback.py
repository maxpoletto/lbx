"""Authorized, seekable MP4 responses with bounded memory on either store."""

from contextlib import closing
from pathlib import Path
from urllib.parse import quote

from flask import Response, abort, request

from .images import source_key


def blocks(stream, remaining):
    with closing(stream):
        while remaining:
            data = stream.read(min(remaining, 256 * 1024))
            if not data:
                raise OSError("Unexpected end of video")
            remaining -= len(data)
            yield data


def playback_response(storage, source):
    size = source["byte_size"]
    start, stop = 0, size
    etag = source["public_id"]
    partial = "Range" in request.headers and request.headers.get("If-Range", f'"{etag}"') == f'"{etag}"'
    if partial:
        ranges = request.range
        if not ranges or ranges.units != "bytes" or len(ranges.ranges) != 1:
            return Response(status=416, headers={"Content-Range": f"bytes */{size}"})
        start, stop = ranges.ranges[0]
        if start < 0:
            start = max(0, size + start)
        if start >= size:
            return Response(status=416, headers={"Content-Range": f"bytes */{size}"})
        stop = min(size, stop or size)

    response = Response(status=206 if partial else 200, mimetype="video/mp4")
    response.set_etag(etag)
    response.accept_ranges = "bytes"
    response.content_length = stop - start
    if partial:
        response.headers["Content-Range"] = f"bytes {start}-{stop - 1}/{size}"
    if request.args.get("download") == "1":
        name = Path(source["filename"]).stem + ".mp4"
        fallback = name if name.isascii() else "video.mp4"
        response.headers.set("Content-Disposition", "attachment", filename=fallback)
        if fallback != name:
            response.headers["Content-Disposition"] += "; filename*=UTF-8''" + quote(name, safe="")
    if request.method != "HEAD":
        try:
            stream = storage.open_range(source_key(source["hash"]), start, stop)
        except FileNotFoundError:
            abort(404)
        response.response = blocks(stream, stop - start)
        response.call_on_close(stream.close)
    return response
