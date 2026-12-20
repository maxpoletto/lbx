import pytest

from conftest import photo
from lbx.cli import initialize, main
from lbx.library import scan
from lbx.util import LBXError, read_json, write_json


@pytest.mark.parametrize("command", [[], ["sync"], ["access", "create"]])
def test_help_matches_short_option(command, capsys):
    def help_text(args):
        with pytest.raises(SystemExit) as caught:
            main(args)
        assert caught.value.code == 0
        output = capsys.readouterr()
        assert not output.err
        return output.out

    output = help_text(["help", *command])
    assert output == help_text([*command, "-h"])
    if not command:
        assert "manifest.json" in output and "sync --dry-run" in output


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
        "Manage access and share": ["access", "share"],
        "Maintain the server": ["audit", "backup"],
    }
    for title, commands in groups.items():
        section = output.split(title + "\n")[1].split("\n\n")[0]
        assert [line.split()[0] for line in section.splitlines()] == commands
        assert all(len(line) <= 80 for line in section.splitlines())


def test_init_reuses_existing_root_manifest_and_photographs(tmp_path):
    root = tmp_path / "archive"
    photo(root / "holiday/IMG_0001.jpg")
    manifest = root / "manifest.json"
    original = b'{ "version": "1", "name": "Archive", "author": "Owner", "max_size": 1024 }\n'
    manifest.write_bytes(original)
    image = (root / "holiday/IMG_0001.jpg").read_bytes()

    credentials_path = initialize(root, name="Ignored new name", author="Ignored new author")

    assert manifest.read_bytes() == original
    assert (root / "holiday/IMG_0001.jpg").read_bytes() == image
    credentials = read_json(credentials_path)
    assert read_json(root / ".lbx/identity.json")["site_id"] == credentials["site_id"]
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


@pytest.mark.parametrize("blocker", ["identity", "credentials", "both"])
def test_init_lists_existing_identity_and_credentials_without_overwriting(tmp_path, capsys, blocker):
    root = tmp_path / "archive"
    manifest = root / "manifest.json"
    write_json(manifest, {"version": "1", "name": "Archive"})
    identity = root / ".lbx/identity.json"
    credentials = tmp_path / "archive.owner.json"
    existing = [manifest]
    if blocker in ("identity", "both"):
        write_json(identity, {"site_id": "existing identity"})
        existing.append(identity)
    if blocker in ("credentials", "both"):
        write_json(credentials, {"api_key": "existing owner key"})
        existing.append(credentials)
    before = {path: path.read_bytes() for path in existing}

    assert main(["init", str(root)]) == 1

    message = capsys.readouterr().err
    assert "these files already exist" in message
    assert str(manifest) not in message
    if blocker in ("identity", "both"):
        assert f"Library identity: {identity}" in message
    else:
        assert not identity.exists()
    if blocker in ("credentials", "both"):
        assert f"Owner credentials: {credentials}" in message
    else:
        assert not credentials.exists()
    assert {path: path.read_bytes() for path in existing} == before


def test_init_honors_alternate_credentials_path_without_replacing_default(tmp_path):
    root = tmp_path / "archive"
    write_json(root / "manifest.json", {"version": "1", "name": "Archive"})
    default_credentials = tmp_path / "archive.owner.json"
    default_credentials.write_text("Keep the old credentials", encoding="utf-8")
    alternate = tmp_path / "owner/new-archive.json"

    assert initialize(root, credentials=alternate) == alternate

    assert default_credentials.read_text(encoding="utf-8") == "Keep the old credentials"
    assert read_json(alternate)["site_id"] == read_json(root / ".lbx/identity.json")["site_id"]


@pytest.mark.parametrize("nested", [False, True])
def test_serve_rejects_server_storage_inside_master(library, monkeypatch, capsys, nested):
    root, credentials_path, _ = library
    data = root / "server-data" if nested else root

    def must_not_create_app(*args, **kwargs):
        pytest.fail("Server wrote data inside the master library")

    monkeypatch.setattr("lbx.web.create_app", must_not_create_app)
    assert main(["serve", "--data", str(data), "--credentials", str(credentials_path)]) == 1

    message = capsys.readouterr().err
    assert "--data points inside the master photo library" in message
    assert str(root) in message
    assert "separate directory" in message
    assert not (data / "lbx.sqlite3").exists()
    if nested:
        assert not data.exists()
