"""LBX: the master filesystem is the source of truth."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("lbx")
except PackageNotFoundError:
    __version__ = "uninstalled"
