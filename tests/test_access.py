import json

import pytest

from conftest import connect_to_test_server
from lbx import profiles
from lbx.cli import main
from lbx.util import write_json


def test_explain_key_and_album_access(library, capsys):
    root, owner, credentials = library
    show = ["--root", str(root), "access", "inspect"]
    assert main([*show, "outer", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["unlocked"] == []
    assert result["public"] == ["trips/norway"]
    assert result["assigned"] == {"outer": ["private"]}
    assert main([*show, "--key", "outer", "--key", "inner", "--paths", "--print0"]) == 0
    assert capsys.readouterr().out == "private/family\0"
    assert main([*show, "private/family", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["alone"] == []
    assert data["requirements"] == [
        {"path": "private", "keys": ["outer"]},
        {"path": "private/family", "keys": ["inner"]},
    ]
    assert main([*show, "private/family"]) == 0
    out = capsys.readouterr().out
    assert "outer AND inner" in out and "combination" in out.lower()
    credentials["access"]["inner"]["expires_at"] = 1
    write_json(owner, credentials, private=True)
    assert main([*show, "--key", "inner", "--key", "outer", "--paths"]) == 0
    assert capsys.readouterr().out == ""
    assert main([*show, "private/family"]) == 0
    assert "expired" in capsys.readouterr().out
    assert not profiles.cache_path(root).exists()


def test_effective_access_and_ambiguous_names(library, capsys):
    root, _, _ = library
    (root / "outer").mkdir()
    show = ["--root", str(root), "access", "inspect"]
    assert main([*show, "outer"]) == 1
    assert "--album" in capsys.readouterr().err
    assert main([*show, "--album", "outer"]) == 0
    assert "Public" in capsys.readouterr().out
    write_json(root / "private/family/manifest.json", {"visibility": "private", "access": ["outer", "inner"]})
    assert main([*show, "--key", "outer", "--paths"]) == 0
    assert capsys.readouterr().out == "private/family\n"
    assert main([*show, "private/family", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["alone"] == ["outer"]
    write_json(root / "private/manifest.json", {"hidden": True})
    assert main([*show, "--key", "outer", "--paths"]) == 0
    assert capsys.readouterr().out == ""
    assert main([*show, "private/family"]) == 0
    assert "Hidden" in capsys.readouterr().out


def test_live_access_reports_are_read_only(library, deployed, capsys, monkeypatch):
    app, _, _ = deployed
    root, _, owner = library
    calls = connect_to_test_server(monkeypatch, app)
    monkeypatch.setenv("LBX_API_KEY", owner["api_key"])
    target = ["--server", "photos.example", "access"]
    write_json(root / "private/manifest.json", {})
    assert main([*target, "list", "--json"]) == 0
    keys = capsys.readouterr().out
    assert "outer" in keys and "secret" not in keys and "hash" not in keys
    assert main([*target, "inspect", "inner", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["revision"] == 1 and report["unlocked"] == []
    assert main([*target, "show", "private", "--apply"]) == 1
    assert main([*target, "revoke", "outer", "--apply"]) == 1
    assert main([*target, "create", "foo"]) == 1
    assert main([*target, "share", "private/family"]) == 1
    assert calls == ["catalog", "catalog"]


@pytest.mark.parametrize("args", [[], ["create"], ["revoke"], ["share"], ["inspect"]])
def test_no_interactive_prompts_on_pipes(library, args, capsys):
    assert main(["--root", str(library[0]), "access", *args]) == 1
    assert "terminal" in capsys.readouterr().err
