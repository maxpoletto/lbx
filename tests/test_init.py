import json

import pytest

from conftest import photo
from lbx.cli import initialize, main
from lbx.library import scan
from lbx.util import LBXError, read_json


@pytest.mark.parametrize(
    "selector", [[], ["my-photos"], ["--library", "mine"], ["--root", "missing"], ["--server", "photos.example"]]
)
@pytest.mark.parametrize("command", [[], ["sync"], ["access", "grant"], ["library", "add"]])
def test_help_matches_short_option_without_loading_library(selector, command, monkeypatch, capsys):
    monkeypatch.setattr("lbx.profiles.select", lambda args: pytest.fail("help should work without a library"))

    def help_text(args):
        with pytest.raises(SystemExit) as caught:
            main(args)
        assert caught.value.code == 0
        output = capsys.readouterr()
        assert not output.err
        return output.out

    output = help_text([*selector, "help", *command])
    assert output == help_text([*command, "-h"])
    if not command:
        assert "manifest.json" in output and "sync --dry-run" in output


def test_help_is_still_valid_as_a_directory_or_key_name(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "help"
    initialize(root, library="mine")
    assert main(["tree", "help"]) == 0
    assert main(["mine", "access", "create", "help"]) == 0
    assert "Created help locally" in capsys.readouterr().out


@pytest.mark.parametrize("args", [["serve", "-h"], ["my-photos", "serve", "-h"], ["help", "serve"]])
def test_serve_help_shows_local_and_standalone_usage(args, capsys):
    with pytest.raises(SystemExit) as result:
        main(args)
    assert result.value.code == 0
    output = capsys.readouterr().out
    assert output.startswith("usage: lbx [LIBRARY | --root DIR] serve ")
    assert "lbx my-photos serve --data" in output
    assert "lbx --root ./photos serve --data" in output
    assert "LBX_API_KEY" in output and "lbx serve --data" in output


def test_help_groups_commands_by_task(capsys):
    with pytest.raises(SystemExit) as result:
        main(["help"])
    assert result.value.code == 0
    output = capsys.readouterr().out
    assert "positional arguments" not in output
    groups = {
        "Set up and edit": ["demo", "init", "library", "album"],
        "Inspect and plan": ["tree", "doctor", "estimate", "benchmark"],
        "Publish and serve": ["serve", "sync", "status"],
        "Manage access and share": ["access"],
        "Maintain the server": ["audit", "backup"],
    }
    for title, commands in groups.items():
        section = output.split(title + "\n")[1].split("\n\n")[0]
        assert [line.split()[0] for line in section.splitlines()] == commands
        assert all(len(line) <= 80 for line in section.splitlines())


@pytest.mark.parametrize("named", [True, False])
def test_init_shows_commands_for_the_new_profile(tmp_path, monkeypatch, capsys, named):
    monkeypatch.chdir(tmp_path)
    options = ["--library", "my-photos"] if named else []
    assert main(["init", "my photos", *options]) == 0
    output = capsys.readouterr().out
    selector = "my-photos" if named else "--root 'my photos'"
    assert f"lbx {selector} serve --data" in output
    assert f"lbx {selector} access show" in output
    assert ("lbx my-photos sync" if named else "lbx sync 'my photos'") in output


def test_init_reuses_existing_root_manifest_and_photographs(tmp_path):
    root = tmp_path / "archive"
    photo(root / "holiday/IMG_0001.jpg")
    manifest = root / "manifest.json"
    original = b'{ "version": "1", "name": "Archive", "author": "Owner", "max_size": 1024 }\n'
    manifest.write_bytes(original)
    image = (root / "holiday/IMG_0001.jpg").read_bytes()

    credentials_path = initialize(root, name="Ignored new name", author="Ignored new author")

    assert read_json(manifest) == dict(json.loads(original), site_id=read_json(credentials_path)["site_id"])
    assert (root / "holiday/IMG_0001.jpg").read_bytes() == image
    credentials = read_json(credentials_path)
    assert read_json(manifest)["site_id"] == credentials["site_id"]
    snapshot, _, _ = scan(root, credentials)
    assert snapshot["site"]["name"] == "Archive"
    assert snapshot["site"]["author"] == "Owner"
    assert snapshot["site"]["max_size"] == 1024
    assert snapshot["media"][0]["caption"] == "IMG_0001"


@pytest.mark.parametrize(
    "contents",
    [
        '{"version":"1","name":"Archive","max_size":-1}',
        "{invalid JSON",
    ],
)
def test_invalid_existing_manifest_does_not_create_identity_or_credentials(tmp_path, contents):
    root = tmp_path / "archive"
    root.mkdir()
    manifest = root / "manifest.json"
    manifest.write_text(contents, encoding="utf-8")

    with pytest.raises(LBXError) as error:
        initialize(root)

    assert str(manifest) in str(error.value)
    assert manifest.read_text(encoding="utf-8") == contents
    assert not (root / ".lbx").exists()
    assert not (tmp_path / "archive.owner.json").exists()


def test_reinitializing_cannot_replace_a_profile(tmp_path, capsys):
    root = tmp_path / "archive"
    path = initialize(root)
    before = path.read_bytes()
    assert main(["init", str(root)]) == 1
    assert "Already initialized" in capsys.readouterr().err
    assert path.read_bytes() == before


def test_init_does_not_use_neighbouring_owner_files(tmp_path):
    root = tmp_path / "archive"
    sibling = tmp_path / "archive.owner.json"
    sibling.write_text("Unrelated file")
    profile = initialize(root)
    assert sibling.read_text() == "Unrelated file"
    assert read_json(profile)["site_id"] == read_json(root / "manifest.json")["site_id"]


@pytest.mark.parametrize("nested", [False, True])
def test_serve_rejects_server_storage_inside_master(library, monkeypatch, capsys, nested):
    root, _, _ = library
    data = root / "server-data" if nested else root

    def must_not_create_app(*args, **kwargs):
        pytest.fail("Server wrote data inside the master library")

    monkeypatch.setattr("lbx.web.create_app", must_not_create_app)
    assert main(["--root", str(root), "serve", "--data", str(data)]) == 1

    message = capsys.readouterr().err
    assert "--data points inside the master photo library" in message
    assert str(root) in message
    assert "separate directory" in message
    assert not (data / "lbx.sqlite3").exists()
    if nested:
        assert not data.exists()
