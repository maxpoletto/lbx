import hashlib
import json
import os
import re
import secrets
import tempfile
from contextlib import contextmanager
from pathlib import Path


class LBXError(ValueError):
    pass


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def is_digest(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def valid_site_id(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value) is not None


def valid_identity(identity):
    return isinstance(identity, dict) and valid_site_id(identity.get("site_id")) and is_digest(identity.get("secret"))


def read_json(path):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise LBXError(f"Duplicate JSON key: {key}")
            result[key] = value
        return result

    try:
        return json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=unique)
    except (OSError, ValueError) as exc:
        raise LBXError(f"{path}: {exc}") from exc


@contextmanager
def atomic_writer(path, *, mode=0o600, encoding=None):
    """Replace the destination only after a complete write in the same directory."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".lbx-")
    try:
        with os.fdopen(fd, "w" if encoding else "wb", encoding=encoding) as out:
            yield out
            out.flush()
            os.fchmod(out.fileno(), mode)
            os.fsync(out.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def write_json(path, value, *, private=False, mode=0o644):
    with atomic_writer(path, mode=0o600 if private else mode, encoding="utf-8") as out:
        json.dump(value, out, ensure_ascii=False, indent=2)
        out.write("\n")


def new_identity():
    return {"site_id": secrets.token_hex(16), "secret": secrets.token_hex(32)}


def clean_path(value, *, empty=False):
    if not isinstance(value, str) or (not value and not empty):
        raise LBXError("A nonempty relative path is required")
    if value == "" and empty:
        return value
    parts = value.split("/")
    if any(not p or p.startswith(".") or "\\" in p or any(ord(c) < 32 for c in p) for p in parts):
        raise LBXError(f"Unsafe path: {value!r}")
    if parts[0] == "_" or (len(parts) == 1 and parts[0] == "robots.txt"):
        raise LBXError(f"Reserved path: {value!r}")
    return value


def text_value(value, lang="en"):
    if isinstance(value, dict):
        return value.get(lang) or value.get("en") or next(iter(value.values()), "")
    return value or ""


def all_text(value):
    if isinstance(value, dict) and all(isinstance(v, str) for v in value.values()):
        return " ".join(value.values())
    if isinstance(value, str):
        return value
    raise LBXError("Text must be a string or a language object")
