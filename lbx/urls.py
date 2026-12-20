"""URL rules shared by the owner CLI, invitations and the viewer."""

from urllib.parse import quote, urlsplit

from .util import LBXError

LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}


def parse_server_url(value):
    error = "Enter an HTTP or HTTPS server URL without credentials, query or fragment."
    if not isinstance(value, str) or any(c.isspace() for c in value) or any(c in value for c in "?#\\"):
        raise LBXError(error)
    try:
        parsed = urlsplit(value.rstrip("/"))
        port = parsed.port  # Validate the port even for URLs that only get printed.
    except ValueError as exc:
        raise LBXError(error) from exc
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None or port == 0:
        raise LBXError(error)
    return parsed


def server_origin(value):
    parsed = parse_server_url(value if "://" in value else "https://" + value)
    if parsed.path or (parsed.scheme == "http" and parsed.hostname not in LOOPBACK_HOSTS):
        raise LBXError("Use a server origin with HTTPS or loopback HTTP and no path")
    host = parsed.hostname
    if ":" in host:
        host = f"[{host}]"
    port = parsed.port
    default = 443 if parsed.scheme == "https" else 80
    suffix = f":{port}" if port and port != default else ""
    return f"{parsed.scheme}://{host}{suffix}"


def content_url(path):
    return "/" + quote(path, safe="/")
