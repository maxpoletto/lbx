import io
import sys
import time

import pytest

from lbx.cli import main
from lbx.util import read_json, write_json


def guided(monkeypatch, args, *answers):
    monkeypatch.setattr(sys, "stdin", io.StringIO("".join(answer + "\n" for answer in answers)))
    return main([str(arg) for arg in args])


def test_guided_create_list_revoke(library, monkeypatch, capsys):
    root, owner, original = library
    monkeypatch.setenv("LBX_API_KEY", "temporary-api-override")
    start = time.time()
    assert guided(monkeypatch, ["access", root], "create", "outer", "friends", "bad", "0", "7", "y") == 0
    saved = read_json(owner)
    key = saved["access"]["friends"]
    assert start + 7 * 86400 <= key["expires_at"] <= time.time() + 7 * 86400
    assert saved["api_key"] == original["api_key"]
    assert owner.stat().st_mode & 0o777 == 0o600
    assert main(["access", "list", str(root)]) == 0
    output = capsys.readouterr().out
    assert "already exists" in output and "positive whole number" in output
    assert "friends: active, expires" in output and "lbx sync" in output
    assert key["token"] not in output and "outer-secret" not in output
    before = owner.read_bytes()
    assert guided(monkeypatch, ["access", root], "revoke", "?", "unknown", "friends", "n") == 0
    assert owner.read_bytes() == before
    assert guided(monkeypatch, ["access", root], "revoke", "friends", "yes") == 0
    assert read_json(owner)["access"]["friends"]["expires_at"] == 0
    assert guided(monkeypatch, ["access", root], "") == 0
    assert "friends: revoked" in capsys.readouterr().out


def test_explicit_access_commands_and_custom_credentials(library, tmp_path, monkeypatch, capsys):
    root, owner, original = library
    custom = tmp_path / "custom owner.json"
    write_json(custom, original, private=True)
    args = [str(root), "new", "--credentials", str(custom)]
    assert main(["access", "create", *args, "--expires", "-1"]) == 1
    assert main(["access", "create", *args]) == 0
    key = read_json(custom)["access"]["new"]
    assert key["expires_at"] is None and key["token"] in capsys.readouterr().out
    assert main(["access", "create", *args]) == 1
    assert main(["access", "revoke", *args]) == 0
    assert read_json(custom)["access"]["new"]["expires_at"] == 0
    assert guided(monkeypatch, ["access", "create", root, "--credentials", custom], "other", "", "y") == 0
    assert "other" in read_json(custom)["access"]
    assert read_json(owner) == original
    assert f"lbx sync {root} --credentials '{custom}'" in capsys.readouterr().out
    album = root / "new"
    album.mkdir()
    assert (
        guided(monkeypatch, ["album", album, "--credentials", custom], "", "", "", "", "", "private", "other", "", "y")
        == 0
    )
    assert read_json(album / "manifest.json")["access"] == ["other"]
    assert f"lbx sync {root} --credentials '{custom}'" in capsys.readouterr().out


def test_guided_access_cancels_without_overwriting_credentials(library, monkeypatch, capsys):
    root, owner, original = library
    before = owner.read_bytes()
    assert guided(monkeypatch, ["access", root], "create", "team", "", "") == 0
    assert guided(monkeypatch, ["access", "revoke", root], "outer") == 1
    assert owner.read_bytes() == before

    def concurrent_edit(*args, **kwargs):
        write_json(owner, dict(original, server="https://example.org"), private=True)
        return "yes"

    monkeypatch.setattr("lbx.sharing.ask", concurrent_edit)
    assert main(["access", "create", str(root), "--expires", "1"]) == 1
    assert "changed during editing" in capsys.readouterr().err
    assert read_json(owner)["access"] == original["access"]


@pytest.mark.parametrize("args", [["access"], ["access", "create"], ["access", "revoke"]])
def test_access_help_explains_workflow(args, capsys):
    with pytest.raises(SystemExit) as exit:
        main(["help", *args])
    assert exit.value.code == 0
    text = capsys.readouterr().out
    assert "sync" in text and "label" in text
    if len(args) == 1:
        assert "lbx access ROOT" in text and "lbx share" in text and "lbx album" in text


def test_guided_photo_link_unlocks_nested_levels_without_editing(library, deployed, monkeypatch, capsys):
    root, owner, original = library
    app, _, _ = deployed
    before = owner.read_bytes()
    cache = root / ".lbx/hash-cache.json"
    cached = cache.read_bytes()
    assert (
        guided(
            monkeypatch, ["share", root], "?", "private/family", "?", "secret.jpg", "https://photos.example.org/", "yes"
        )
        == 0
    )
    output, link = capsys.readouterr().out.rstrip().rsplit("\n", 1)
    assert "private/family" in output and "secret.jpg" in output
    assert "Included keys  outer, inner" in output
    assert "outer-secret" not in output and "inner-secret" not in output
    assert link.startswith("https://photos.example.org/private/family/secret.jpg?key=")
    assert link.count("key=") == 2
    assert all(key["token"] in link for key in original["access"].values())
    client = app.test_client()
    assert client.get("/private/family/secret.jpg").status_code == 403
    redirect = client.get(link.removeprefix("https://photos.example.org"))
    assert redirect.status_code == 303 and "key=" not in redirect.location
    assert client.get(redirect.location).status_code == 200
    assert owner.read_bytes() == before
    assert cache.read_bytes() == cached


def test_guided_public_link_handles_spaces_and_skips_hashing(library, monkeypatch, capsys):
    root, _, _ = library
    directory = root / "trips/lac été"
    directory.mkdir()
    (directory / "01 #1.jpg").write_bytes(b"no decoding needed")
    assert (
        guided(monkeypatch, ["share", root], "bad", "trips/lac été", "01 #1.jpg", "bad URL", "https://example.org", "y")
        == 0
    )
    output = capsys.readouterr().out
    assert "No such folder" in output and "Enter an HTTP" in output
    assert output.endswith("https://example.org/trips/lac%20%C3%A9t%C3%A9/01%20%231.jpg\n")
    assert "?key=" not in output
    assert not (root / ".lbx/hash-cache.json").exists()


def test_guided_folder_requires_visible_album_and_suggests_only_active_keys(library, monkeypatch, capsys):
    root, owner, credentials = library
    credentials["access"]["old"] = {"token": "retired-key-" + "a" * 32, "expires_at": 1}
    write_json(owner, credentials, private=True)
    write_json(root / "private/manifest.json", {})
    write_json(root / "private/family/manifest.json", {"visibility": "private", "access": ["old", "outer", "inner"]})
    assert (
        guided(
            monkeypatch,
            ["share", root, "private", "--server", "https://photos.example.org"],
            "?",
            "private/family",
            "old",
            "outer",
            "y",
        )
        == 0
    )
    output = capsys.readouterr().out
    assert "Choose one matching label from inner, outer" in output
    assert "Choose a listed label" in output
    assert "inner-secret" not in output and "retired-key" not in output
    assert output.endswith("/private?key=" + credentials["access"]["outer"]["token"] + "\n")


def test_guided_share_cancels_or_rejects_unavailable_content(library, monkeypatch, capsys):
    root, owner, credentials = library
    args = ["share", root, "private/family"]
    assert guided(monkeypatch, args, "", "n") == 0
    assert guided(monkeypatch, args) == 1
    credentials["access"]["outer"]["expires_at"] = 0
    write_json(owner, credentials, private=True)
    assert guided(monkeypatch, args) == 1
    write_json(root / "private/family/manifest.json", {"enabled": False})
    assert guided(monkeypatch, args) == 1
    assert guided(monkeypatch, ["share", root, "private"]) == 1
    output = capsys.readouterr()
    assert "Cancelled" in output.out and "No active key" in output.err
    assert "disabled" in output.err and "No enabled album" in output.err
    assert "key=" not in output.out + output.err
    assert "inner-secret" not in output.out + output.err


def test_explicit_share_remains_one_line_and_checks_keys(library, monkeypatch, capsys):
    root, _, credentials = library
    monkeypatch.setenv("LBX_SERVER", "https://photos.example.org/")
    args = ["share", str(root), "private/family", "--label", "outer", "--label", "inner"]
    assert main(args) == 0
    outer, inner = (credentials["access"][k]["token"] for k in ("outer", "inner"))
    assert capsys.readouterr().out == f"https://photos.example.org/private/family?key={outer}&key={inner}\n"
    assert main([*args, "--label", "unknown"]) == 1
    assert main([*args, "--server", "https://example.org/?foo"]) == 1
    assert main(["access", "revoke", str(root), "inner"]) == 0
    assert main(args) == 1
    output = capsys.readouterr()
    assert "revoked or expired" in output.err
    assert "key=" not in output.out + output.err


def test_share_help_explains_keys_and_explicit_form(capsys):
    with pytest.raises(SystemExit) as exit:
        main(["share", "-h"])
    assert exit.value.code == 0
    help_text = capsys.readouterr().out
    assert "lbx share ROOT" in help_text and "lbx access" in help_text
    assert "Tab" in help_text and "parent folders" in help_text
    assert "--label friends --label guests" in help_text
