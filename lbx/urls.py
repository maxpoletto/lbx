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


def content_url(path):
    return "/" + quote(path, safe="/")
