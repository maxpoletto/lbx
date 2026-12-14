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
    custom = tmp_path / "custom.json"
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
