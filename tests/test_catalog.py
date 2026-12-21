import json

import pytest

from conftest import connect_to_test_server
from lbx.cli import main
from lbx.util import write_json
from lbx.web import create_app


def test_catalog_is_private_and_never_returns_secrets(deployed, library):
    app, _, _ = deployed
    client = app.test_client()
    url = "/_/api/v1/catalog"
    owner = library[2]
    assert client.get(url).status_code == 401
    headers = {"Authorization": "Bearer " + owner["api_key"]}
    response = client.get(url, headers=headers)
    data = response.json
    assert data["site_id"] == owner["site_id"] and data["revision"] == 1
    assert data["counts"] == {"private/family": 1, "trips/norway": 1}
    assert data["keys"]["outer"] == {"expires_at": None}
    assert response.cache_control.no_store
    for secret in ("token", "secret", "hash", "fjord.jpg", owner["api_key"]):
        assert secret not in response.text
    assert client.post(url, headers=headers).status_code == 405


def test_remote_reports_without_local_credentials_or_mount(library, deployed, monkeypatch, capsys):
    root, owner, creds = library
    app, _, _ = deployed
    calls = connect_to_test_server(monkeypatch, app)
    target = ["--server", "photos.example"]
    assert main([*target, "tree"]) == 1
    assert not calls
    monkeypatch.setenv("LBX_API_KEY", "wrong")
    assert main([*target, "tree"]) == 1
    monkeypatch.setenv("LBX_API_KEY", creds["api_key"])
    owner.unlink()
    root.rename(root.with_name("moved"))
    assert main([*target, "tree"]) == 0
    out = capsys.readouterr().out
    assert "Server revision 1" in out and "outer AND inner" in out
    assert main([*target, "status"]) == 0
    assert json.loads(capsys.readouterr().out)["revision"] == 1
    assert calls == ["catalog", "catalog", "status"]


def test_named_server_reads_one_published_revision(library, deployed, monkeypatch, capsys):
    root, _, _ = library
    app, repo, _ = deployed
    connect_to_test_server(monkeypatch, app)
    assert main(["library", "add", "mine", "--root", str(root), "--server", "photos.example"]) == 0
    write_json(root / "trips/manifest.json", {"enabled": False})
    assert main(["--server", "https://photos.example:443/", "tree", "--summary"]) == 0
    remote = capsys.readouterr().out
    assert main(["tree", "--data", str(repo.data_dir), "--summary"]) == 0
    assert remote == capsys.readouterr().out
    assert main(["--server", "photos.example.evil", "tree"]) == 1
    root.rename(root.with_name("unmounted"))
    assert main(["--server", "photos.example", "tree"]) == 1
    assert "LBX_API_KEY" in capsys.readouterr().err
    assert not root.exists()


@pytest.mark.parametrize("command", [["sync"], ["album"], ["init", "/invalid"], ["tree", "--data", "."]])
def test_remote_selector_rejects_writes_and_ambiguous_targets(command, capsys):
    assert main(["--server", "photos.example", *command]) == 1
    assert "read-only" in capsys.readouterr().err


def test_empty_server_reports_error(tmp_path, monkeypatch, capsys):
    app = create_app(tmp_path / "empty", api_key="test")
    connect_to_test_server(monkeypatch, app)
    monkeypatch.setenv("LBX_API_KEY", "test")
    assert main(["--server", "photos.example", "tree"]) == 1
    assert "No library published" in capsys.readouterr().err
