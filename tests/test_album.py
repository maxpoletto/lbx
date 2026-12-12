import io
import sys

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document

from conftest import photo
from lbx.album import edit_tags, library_tags, load_album
from lbx.cli import main
from lbx.library import scan
from lbx.util import LBXError, read_json, write_json


def test_album_uses_same_inheritance_and_cover_choices_as_sync(library):
    root, _, credentials = library
    directory = root / "trips/norway"
    write_json(root / "manifest.json", {"version": "1", "name": "Archive", "tags": ["photos"],
                                       "sort_order": "mtime", "filter": ["exclude:*.JPG"]})
    write_json(directory.parent / "manifest.json", {"tags": ["travel"], "sort_order": "name:rev",
                                                    "filter": ["include:keep*"]})
    write_json(directory / "manifest.json", {"tags": ["summer"], "filter": ["exclude:keep-out*"]})
    for name in ("keep.JPG", "skip.JPG", "keep-out.jpg", ".hidden.jpg"):
        photo(directory / name)

    album = load_album(directory)
    assert album.root == root
    assert album.inherited_sort == "name:rev"
    assert album.inherited_tags == {"photos", "travel"}
    assert album.photos == ["fjord.jpg", "keep.JPG"]
    assert not (root / ".lbx/hash-cache.json").exists()

    snapshot, _, _ = scan(root, credentials)
    assert album.photos == [m["filename"] for m in snapshot["media"] if m["album"] == "trips/norway"]


def test_tag_suggestions_include_photo_tags_and_skip_hidden_and_linked_trees(library, tmp_path):
    root, _, _ = library
    write_json(root / "2024/album/manifest.json", {"tags": ["summer", "Sicilia"],
                                                 "media": {"a.jpg": {"tags": ["New York"]}}})
    write_json(root / ".hidden/manifest.json", {"tags": ["hidden"]})
    write_json(tmp_path / "other/manifest.json", {"tags": ["outside"]})
    (root / "linked").symlink_to(tmp_path / "other", target_is_directory=True)
    (root / "linked-file").mkdir()
    (root / "linked-file/manifest.json").symlink_to(tmp_path / "other/manifest.json")
    assert library_tags(root) == {"summer", "travel", "Sicilia", "New York"}


def test_reject_root_folder_and_linked_album_or_manifest(library):
    root, _, _ = library
    for directory in (root, root / "trips"):
        with pytest.raises(LBXError, match="leaf album"):
            load_album(directory)
    (root / "linked").symlink_to(root / "trips/norway", target_is_directory=True)
    with pytest.raises(LBXError, match="symlinks"):
        load_album(root / "linked")
    (root / "new").mkdir()
    (root / "new/manifest.json").symlink_to(root / "trips/norway/manifest.json")
    with pytest.raises(LBXError, match="symlinks"):
        load_album(root / "new")


def test_tag_menu_completes_whole_phrases_and_updates_choices(monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    inputs = iter(["family r", ""])

    def select(label, *, completer, complete_while_typing):
        prefix = next(inputs)
        matches = list(completer.get_completions(Document(prefix), CompleteEvent(completion_requested=True)))
        if prefix:
            assert [c.text for c in matches] == ["Family reunion"]
            assert matches[0].start_position == -len(prefix)
            return matches[0].text
        assert [c.text for c in matches] == ["Family holiday", "-Family reunion"]
        return ""

    monkeypatch.setattr("lbx.album.prompt", select)
    data = {}
    edit_tags(data, {"travel"}, {"Family holiday", "Family reunion", "travel"})
    assert data == {"tags": ["Family reunion"]}


def run_editor(monkeypatch, directory, *answers):
    monkeypatch.setattr(sys, "stdin", io.StringIO("".join(answer + "\n" for answer in answers)))
    return main(["album", str(directory)])


def test_create_album_from_suggestions_and_new_tags(library, monkeypatch, capsys):
    root, _, credentials = library
    directory = root / "trips/lakes"
    photo(directory / "lake view.JPG")
    photo(directory / "skip.jpg")
    write_json(directory.parent / "manifest.json", {"tags": ["travel"], "filter": ["exclude:skip*"]})
    assert run_editor(monkeypatch, directory, "Lecco", "Lake Como", "?", "summer", "blue hour", "summer",
                      "travel", "", "invalid", "name:rev", "skip.jpg", "lake view.JPG", "yes") == 0
    output = capsys.readouterr().out
    assert "summer" in output.split("Tag [none]")[1]
    assert "Inherited tags  travel" in output
    assert output.count("Choose a listed value") == 2
    assert read_json(directory / "manifest.json") == {
        "title": "Lecco", "description": "Lake Como", "tags": ["summer", "blue hour"],
        "title_photo": "lake view.JPG", "sort_order": "name:rev",
    }
    assert not (root / ".lbx/hash-cache.json").exists()
    snapshot, _, _ = scan(root, credentials)
    album = next(n for n in snapshot["nodes"] if n["path"] == "trips/lakes")
    assert album["tags"] == ["blue hour", "summer", "travel"]


def test_update_preserves_translations_private_access_and_media(library, monkeypatch):
    root, _, _ = library
    directory = root / "trips/norway"
    path = directory / "manifest.json"
    before = dict(read_json(path), visibility="private", access=["outer"], description="Old text",
                  sort_order="name", title_photo="fjord.jpg")
    write_json(path, before, private=True)
    assert run_editor(monkeypatch, directory, "", "Norvegia 2026", "-", "-summer", "winter", "", "-", "-", "y") == 0
    expected = dict(before, title={"en": "Norway", "it": "Norvegia 2026"}, tags=["winter"])
    for field in ("sort_order", "title_photo", "description"):
        expected.pop(field)
    assert read_json(path) == expected
    assert path.stat().st_mode & 0o777 == 0o600


def test_keep_defaults_without_creating_or_expanding_manifest(library, monkeypatch):
    root, _, _ = library
    directory = root / "trips/new"
    photo(directory / "photo.jpg")
    (directory / "readme.md").write_text("Album notes")
    assert run_editor(monkeypatch, directory, "", "", "", "", "") == 0
    assert not (directory / "manifest.json").exists()
    assert run_editor(monkeypatch, directory, "", "", "new tag", "", "", "", "y") == 0
    assert read_json(directory / "manifest.json") == {"tags": ["new tag"]}


@pytest.mark.parametrize("answers,code", [(["New", ""], 1), (["New", "", "", "", "", "n"], 0)])
def test_cancel_or_eof_preserves_existing_bytes(library, monkeypatch, answers, code):
    root, _, _ = library
    directory = root / "private/family"
    path = directory / "manifest.json"
    before = path.read_bytes()
    assert run_editor(monkeypatch, directory, *answers) == code
    assert path.read_bytes() == before


def test_changed_manifest_during_prompt_is_not_overwritten(library, monkeypatch, capsys):
    root, _, _ = library
    directory = root / "private/family"
    path = directory / "manifest.json"
    concurrent = dict(read_json(path), tags=["concurrent"])

    def answer(label, *args):
        if label == "Save changes?":
            write_json(path, concurrent)
            return "y"
        return "Updated" if label == "Title" else ""

    monkeypatch.setattr("lbx.album.ask", answer)
    assert main(["album", str(directory)]) == 1
    assert "changed during editing" in capsys.readouterr().err
    assert read_json(path) == concurrent


def test_cancel_during_tag_entry_and_invalid_manifest(library, monkeypatch, capsys):
    root, _, _ = library
    directory = root / "trips/rome"
    directory.mkdir()
    path = directory / "manifest.json"

    def interrupt(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr("lbx.album.edit_tags", interrupt)
    assert run_editor(monkeypatch, directory, "Roma", "") == 1
    assert "Cancelled" in capsys.readouterr().err
    assert not path.exists()

    path.write_text('{"tags":"Rome"}')
    assert run_editor(monkeypatch, directory) == 1
    assert "tags must be a list" in capsys.readouterr().err
    assert path.read_text() == '{"tags":"Rome"}'
