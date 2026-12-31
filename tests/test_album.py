import io
import sys

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document

from conftest import photo
from lbx import profiles
from lbx.album import edit_tags, library_tags, load_album
from lbx.cli import main
from lbx.library import scan
from lbx.util import LBXError, read_json, write_json


def test_album_uses_same_inheritance_and_cover_choices_as_sync(library):
    root, _, credentials = library
    directory = root / "trips/norway"
    write_json(
        root / "manifest.json",
        {
            "version": "1",
            "site_id": credentials["site_id"],
            "name": "Archive",
            "tags": ["photos"],
            "sort_order": "mtime",
            "filter": ["exclude:*.JPG"],
        },
    )
    write_json(
        directory.parent / "manifest.json", {"tags": ["travel"], "sort_order": "name:rev", "filter": ["include:keep*"]}
    )
    write_json(directory / "manifest.json", {"tags": ["summer"], "filter": ["exclude:keep-out*"]})
    for name in ("keep.JPG", "skip.JPG", "keep-out.jpg", ".hidden.jpg"):
        photo(directory / name)

    album = load_album(directory)
    assert album.root == root
    assert album.inherited_sort == "name:rev"
    assert album.inherited_tags == {"photos", "travel"}
    assert album.photos == ["fjord.jpg", "keep.JPG"]
    assert not profiles.cache_path(root).exists()

    snapshot, _, _ = scan(root, credentials)
    assert album.photos == [m["filename"] for m in snapshot["media"] if m["album"] == "trips/norway"]


def test_tag_suggestions_include_photo_tags_and_skip_hidden_and_linked_trees(library, tmp_path):
    root, _, _ = library
    write_json(
        root / "2024/album/manifest.json", {"tags": ["summer", "Sicilia"], "media": {"a.jpg": {"tags": ["New York"]}}}
    )
    write_json(root / ".hidden/manifest.json", {"tags": ["hidden"]})
    write_json(tmp_path / "other/manifest.json", {"tags": ["outside"]})
    (root / "linked").symlink_to(tmp_path / "other", target_is_directory=True)
    (root / "linked-file").mkdir()
    (root / "linked-file/manifest.json").symlink_to(tmp_path / "other/manifest.json")
    assert library_tags(root) == {"summer", "travel", "Sicilia", "New York"}


def test_reject_intermediate_folder_and_linked_album_or_manifest(library):
    root, _, _ = library
    with pytest.raises(LBXError, match="leaf album"):
        load_album(root / "trips")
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


def test_edit_root_guides_library_and_inherited_settings(library, monkeypatch, capsys):
    root, owner, credentials = library
    path = root / "manifest.json"
    child = root / "trips/norway/manifest.json"
    untouched = {p: p.read_bytes() for p in (child, owner)}
    assert (
        run_editor(
            monkeypatch,
            root,
            "-",
            "Archive",
            "",
            "A. Photographer",
            "https://example.org",
            "Family pictures",
            "?",
            "travel",
            "",
            "name:rev",
            "pick",
            "travel",
            "summer",
            "",
            "display",
            "0",
            "20001",
            "1600",
            "invalid",
            "both",
            "small",
            "0",
            "240",
            "circle",
            "square",
            "maybe",
            "n",
            "yes",
            "no",
            "skip:*.png",
            "exclude:*.png",
            "include:*",
            "",
            "",
            "",
            "private",
            "",
            "outer",
            "inner",
            "",
            "y",
        )
        == 0
    )
    output = capsys.readouterr().out
    assert "Library  " in output and "Cover photo" not in output
    assert "summer" in output.split("Tag [none]")[1]
    assert "max_size must be an integer" in output and "thumbnail_size must be an integer" in output
    assert "Invalid filter rule" in output and "requires at least one access key" in output
    assert "thumbnail_size  240" in output and "show_captions  false" in output
    assert read_json(path) == {
        "version": "1",
        "site_id": credentials["site_id"],
        "name": "Archive",
        "default_hidden": True,
        "title": "Archive",
        "author": "A. Photographer",
        "url": "https://example.org",
        "description": "Family pictures",
        "tags": ["travel"],
        "sort_order": "name:rev",
        "featured_tags": ["travel", "summer"],
        "upload_mode": "display",
        "max_size": 1600,
        "cache_formats": ["jpeg", "webp"],
        "thumbnail_size": 240,
        "thumbnail_shape": "square",
        "show_captions": False,
        "show_photo_numbers": True,
        "filter": ["exclude:*.png", "include:*"],
        "visibility": "private",
        "access": ["outer", "inner"],
    }
    assert all(p.read_bytes() == before for p, before in untouched.items())
    assert not profiles.cache_path(root).exists()
    snapshot, _, _ = scan(root, credentials)
    assert snapshot["site"]["max_size"] == 1600
    assert snapshot["site"]["featured_tags"] == ["travel", "summer"]
    album = next(n for n in snapshot["nodes"] if n["path"] == "trips/norway")
    assert album["grid"]["thumbnail_size"] == 240 and not album["grid"]["show_captions"]
    assert album["acl"] == [["inner", "outer"]]


def test_edit_root_before_init_preserves_translations_and_resets_overrides(tmp_path, monkeypatch, capsys):
    path = tmp_path / "manifest.json"
    original = {
        "version": "1",
        "name": "Old",
        "title": {"en": "Home", "it": "Inizio"},
        "visibility": "private",
        "access": ["family"],
        "max_size": 1200,
        "cache_formats": ["webp"],
        "show_captions": False,
        "thumbnail_size": 300,
        "filter": ["exclude:*.tif"],
    }
    write_json(path, original, private=True)
    assert (
        run_editor(
            monkeypatch,
            tmp_path,
            "New",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "0",
            "-",
            "-",
            "",
            "-",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "y",
        )
        == 0
    )
    expected = dict(original, name="New", max_size=0)
    del expected["show_captions"], expected["thumbnail_size"], expected["cache_formats"]
    assert read_json(path) == expected
    assert path.stat().st_mode & 0o777 == 0o600
    assert "lbx init" in capsys.readouterr().out


def test_root_defaults_and_cancel_leave_bytes_untouched(library, monkeypatch, capsys):
    root, _, _ = library
    path = root / "manifest.json"
    before = path.read_bytes()
    assert run_editor(monkeypatch, root, *([""] * 20)) == 0
    assert "No changes." in capsys.readouterr().out
    assert run_editor(monkeypatch, root, "New name", *([""] * 19), "n") == 0
    assert "Cancelled" in capsys.readouterr().out
    assert path.read_bytes() == before


def test_create_album_from_suggestions_and_new_tags(library, monkeypatch, capsys):
    root, _, credentials = library
    directory = root / "trips/lakes"
    photo(directory / "lake view.JPG")
    photo(directory / "skip.jpg")
    write_json(directory.parent / "manifest.json", {"tags": ["travel"], "filter": ["exclude:skip*"]})
    assert (
        run_editor(
            monkeypatch,
            directory,
            "Lecco",
            "Lake Como",
            "?",
            "summer",
            "blue hour",
            "summer",
            "travel",
            "",
            "invalid",
            "name:rev",
            "",
            "skip.jpg",
            "lake view.JPG",
            "lake view.JPG",
            "",
            "",
            "yes",
        )
        == 0
    )
    output = capsys.readouterr().out
    assert "summer" in output.split("Tag [none]")[1]
    assert "Inherited tags  travel" in output
    assert output.count("Choose a listed value") == 2
    assert read_json(directory / "manifest.json") == {
        "title": "Lecco",
        "description": "Lake Como",
        "tags": ["summer", "blue hour"],
        "highlight_photo": "lake view.JPG",
        "title_photo": "lake view.JPG",
        "sort_order": "name:rev",
    }
    assert not profiles.cache_path(root).exists()
    snapshot, _, _ = scan(root, credentials)
    album = next(n for n in snapshot["nodes"] if n["path"] == "trips/lakes")
    assert album["tags"] == ["blue hour", "summer", "travel"]


def test_update_preserves_translations_private_access_and_media(library, monkeypatch):
    root, _, _ = library
    directory = root / "trips/norway"
    path = directory / "manifest.json"
    before = dict(
        read_json(path),
        visibility="private",
        access=["outer"],
        description="Old text",
        sort_order="name",
        title_photo="fjord.jpg",
    )
    write_json(path, before, private=True)
    assert (
        run_editor(
            monkeypatch, directory, "", "Norvegia 2026", "-", "-summer", "winter", "", "-", "", "", "-", "", "", "", "y"
        )
        == 0
    )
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
    assert run_editor(monkeypatch, directory, *([""] * 9)) == 0
    assert not (directory / "manifest.json").exists()
    assert run_editor(monkeypatch, directory, "", "", "new tag", "", "", "", "", "", "", "", "y") == 0
    assert read_json(directory / "manifest.json") == {"tags": ["new tag"]}


def test_enable_album_and_assign_private_labels_in_one_edit(library, monkeypatch, capsys):
    root, owner, credentials = library
    directory = root / "2002/mountains"
    photo(directory / "snow.jpg")
    path = directory / "manifest.json"
    write_json(path, {"hidden": True, "aliases": ["old"]})
    before = owner.read_bytes()
    assert (
        run_editor(
            monkeypatch, directory, "", "", "", "", "", "", "", "yes", "private", "?", "missing", "inner", "", "y"
        )
        == 0
    )
    output = capsys.readouterr().out
    assert "Choose an active key" in output and "will be private" in output
    assert "inner-secret" not in output
    assert read_json(path) == {"aliases": ["old"], "hidden": False, "visibility": "private", "access": ["inner"]}
    assert owner.read_bytes() == before
    snapshot, _, _ = scan(root, credentials)
    node = next(n for n in snapshot["nodes"] if n["path"] == "2002/mountains")
    assert node["enabled"] and node["acl"] == [["inner"]]
    assert run_editor(monkeypatch, directory, "", "", "", "", "", "", "", "n", "", "", "y") == 0
    assert read_json(path)["hidden"] is True
    assert run_editor(monkeypatch, directory, "", "", "", "", "", "", "", "-", "", "", "y") == 0
    assert "hidden" not in read_json(path)


def test_album_reports_effective_inherited_settings(library, monkeypatch, capsys):
    root, _, _ = library
    directory = root / "private/new"
    directory.mkdir()
    assert run_editor(monkeypatch, directory, "", "", "", "", "", "yes", "public", "y") == 0
    output = capsys.readouterr().out
    assert "outer" in output and "will be private" in output
    write_json(directory.parent / "manifest.json", {"hidden": True})
    assert run_editor(monkeypatch, directory, *([""] * 7)) == 0
    output = capsys.readouterr().out
    assert "cannot override" in output and "will be hidden" in output


@pytest.mark.parametrize("answers,code", [(["New", ""], 1), (["New", "", "", "", "", "", "", "", "", "", "n"], 0)])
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


def test_root_video_defaults_and_album_poster(library, monkeypatch, capsys):
    root, _, _ = library
    path = root / "manifest.json"
    assert run_editor(monkeypatch, root, *([""] * 17), "both", "display", "0", "720", "24", "", "19", "", "", "y") == 0
    assert "video.max_resolution" in capsys.readouterr().out
    assert read_json(path)["video"] == {"upload_mode": "display", "max_resolution": 720, "max_fps": 24, "quality": 19}
    album = root / "trips/norway"
    (album / "new.MOV").touch()
    assert "new.MOV" in load_album(album).photos
    assert run_editor(monkeypatch, root, *([""] * 17), "photos", "", "", "y") == 0
    assert "new.MOV" not in load_album(album).photos


def test_video_editor_scopes_choices_and_resets_to_inheritance(library, monkeypatch, capsys):
    root, _, _ = library
    master = root / "manifest.json"
    folder = root / "trips/manifest.json"
    album = root / "trips/norway/manifest.json"
    write_json(master, dict(read_json(master), sync=["photos", "videos"], video={"max_resolution": 720, "quality": 18}))
    before = master.read_bytes()
    original = read_json(album)
    (album.parent / "test.mov").touch()
    assert "test.mov" in load_album(album.parent).photos

    def edit(path, *answers):
        monkeypatch.setattr(sys, "stdin", io.StringIO("\n".join(answers) + "\n"))
        assert main(["--root", str(root), "album", path]) == 0

    edit("trips", "", "", "", "", "photos", "", "", "y")
    assert read_json(folder)["sync"] == ["photos"]
    assert "test.mov" not in load_album(album.parent).photos
    assert read_json(album) == original
    edit("trips/norway", *([""] * 5), "both", "display", "", "24", "", "", *([""] * 4), "y")
    out = capsys.readouterr().out
    assert "[720]" in out and "[18]" in out
    assert "JPEG preview" in out
    assert read_json(album) == original | {
        "sync": ["photos", "videos"],
        "video": {"upload_mode": "display", "max_fps": 24},
    }
    assert "test.mov" in load_album(album.parent).photos
    edit("trips/norway", *([""] * 5), "-", *([""] * 4), "y")
    assert "sync" not in read_json(album)
    assert "test.mov" not in load_album(album.parent).photos
    edit("trips", *([""] * 4), "-", *([""] * 7), "y")
    assert "sync" not in read_json(folder)
    assert "test.mov" in load_album(album.parent).photos
    assert master.read_bytes() == before


def test_album_editor_can_enable_a_video_and_select_its_poster_at_once(library, monkeypatch):
    root, _, _ = library
    directory = root / "clips"
    directory.mkdir()
    (directory / "test.mov").touch()
    root_before = (root / "manifest.json").read_bytes()

    def answer(label, current="", choices=()):
        if label.startswith("Synchronize"):
            return "both"
        if label.startswith("Video uploads"):
            assert current == "display"
            return "display"
        if label.startswith("Highlight photo"):
            assert "test.mov" in choices
            return "test.mov"
        return "y" if label == "Save changes?" else ""

    monkeypatch.setattr("lbx.album.ask", answer)
    assert main(["album", str(directory)]) == 0
    assert read_json(directory / "manifest.json") == {
        "sync": ["photos", "videos"],
        "video": {"upload_mode": "display"},
        "highlight_photo": "test.mov",
    }
    assert (root / "manifest.json").read_bytes() == root_before
