"""Album ordering shared by manifests, the editor and the gallery."""

import re
from datetime import datetime
from functools import lru_cache

SORTS = {
    "taken": "Date taken",
    "taken:rev": "Newest first",
    "smart": "Smart date",
    "smart:rev": "Smart date, newest",
    "name": "Filename",
    "name:rev": "Filename, reverse",
    "mtime": "File date",
    "mtime:rev": "File date, newest",
}

# Match complete timestamps, including the optional millisecond suffix on phone
# exports. Compare to the same whole-second precision as EXIF and video dates.
TIMESTAMP = re.compile(
    r"(?<!\d)(\d{8}|\d{4}-\d{2}-\d{2})[T _-]?"
    r"(\d{6}|\d{2}-\d{2}-\d{2}|\d{2}\.\d{2}\.\d{2}|\d{2}:\d{2}:\d{2})"
    r"(?:\d{3})?(?!\d)",
    re.ASCII | re.IGNORECASE,
)


@lru_cache(maxsize=4096)
def filename_time(filename):
    for date, clock in TIMESTAMP.findall(filename):
        clock = clock.replace("-", ":").replace(".", ":")
        try:
            return datetime.fromisoformat(f"{date}T{clock}").isoformat()
        except ValueError:
            continue
    return None


CAPTURE_TIME = "v.taken,json_extract(s.metadata,'$.taken')"
FILE_TIME = "strftime('%Y-%m-%dT%H:%M:%S',m.mtime,'unixepoch')"
FIELDS = {
    "name": "m.filename COLLATE NOCASE",
    "mtime": "m.mtime",
    "taken": f"coalesce({CAPTURE_TIME},{FILE_TIME})",
    "smart": f"coalesce({CAPTURE_TIME},filename_time(m.filename),{FILE_TIME})",
}


def media_order(db, sort):
    key, _, reverse = sort.partition(":")
    if key == "smart":
        # SQLite's coalesce calls Python only for entries missing a capture date.
        db.create_function("filename_time", 1, filename_time, deterministic=True)
    direction = "DESC" if reverse else "ASC"
    return f"{FIELDS[key]} {direction},m.filename {direction}"
