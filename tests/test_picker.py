import unicodedata

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from conftest import photo
from lbx.access import Access
from lbx.library import inventory
from lbx.picker import AlbumSelection, choose_albums
from lbx.util import write_json


@pytest.fixture
def access(library):
    root, _, owner = library
    for album in ["2025/ski", "2026/Alps/Rigi", "2026/Alps/Hausstock", "2026/Bös Fülen", "2026/hidden"]:
        photo(root / album / "pic.jpg")
    write_json(root / "2026/hidden/manifest.json", {"enabled": False})
    return Access(inventory(root, owner).nodes, owner["access"])


def pick(access, keys, action="grant", name="inner"):
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        pipe.send_text(keys + "\r")
        return choose_albums(access, action, name)


def test_tree_distinguishes_blocked_disabled_and_available(access):
    view = AlbumSelection(access, "grant", "inner")
    assert view.rows[0][1] == "├── 2025/"
    assert ("2026/Alps/Rigi", "│   │   └── Rigi") in view.rows
    assert view.eligible == {
        "2025/ski",
        "2026/Alps/Rigi",
        "2026/Alps/Hausstock",
        "2026/Bös Fülen",
        "2026/hidden",
        "trips/norway",
    }
    assert "blocked by private" in view.status["private/family"]
    assert "Disabled" in view.status["2026/hidden"]
    assert "Public" in view.status["2026/Bös Fülen"]


def test_space_toggles_folder_and_partial_tree_selection(access):
    assert pick(access, "2026 ") == ["2026/Alps/Hausstock", "2026/Alps/Rigi", "2026/Bös Fülen", "2026/hidden"]
    assert pick(access, "2026  ") == []
    assert pick(access, "2026 \x1b[B ") == ["2026/Bös Fülen", "2026/hidden"]
    assert pick(access, "2026\x1b[B ") == ["2026/Alps/Hausstock", "2026/Alps/Rigi"]


def test_all_and_none_are_scoped_to_filtered_albums(access):
    assert pick(access, "\x01") == sorted(AlbumSelection(access, "grant", "inner").eligible)
    assert pick(access, "\x01\x0e") == []
    assert pick(access, "2025\x01\x152026\x01\x15alps\x0e") == ["2025/ski", "2026/Bös Fülen", "2026/hidden"]
    assert pick(access, unicodedata.normalize("NFD", "bös") + "\x01") == ["2026/Bös Fülen"]
    assert pick(access, "nonexistent\x01") == []


def test_remove_all_targets_only_the_selected_keys_local_assignments(access):
    assert pick(access, "\x01", action="remove") == ["private/family"]
    assert pick(access, "\x01", action="grant", name="outer")[-2:] == ["private/family", "trips/norway"]


def test_folder_marker_and_navigation(access):
    view = AlbumSelection(access, "grant", "inner")
    view.filter("Rigi")
    view.toggle()
    view.filter("")
    assert view.marker("2026/Alps/Rigi") == "[x]"
    assert view.marker("2026/Alps") == "[-]"
    assert view.marker("2026") == "[-]"
    assert view.marker("2025") == "[ ]"
    assert view.targets["2026/hidden"] == {"2026/hidden"}
    assert pick(access, "\x1b[F \x1b[H ") == ["2025/ski", "trips/norway"]
