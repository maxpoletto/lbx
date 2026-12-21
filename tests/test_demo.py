"""Run the packaged demo and CLI startup paths without opening sockets."""

import json
import sqlite3

import pytest

from lbx import profiles
from lbx.cli import main
from lbx.util import read_json, write_json
from lbx.web import create_app


def test_demo_restart_keeps_keys_and_local_edits_and_uses_selected_port(tmp_path, monkeypatch):
    args = ["demo", "--directory", str(tmp_path)]
    servers = []

    def capture_server(app, **kwargs):
        servers.append((app, kwargs))

    monkeypatch.setattr("flask.Flask.run", capture_server)
    assert main([*args, "--no-serve"]) == 0
    assert not servers
    config = profiles.config_path(profiles.identity_id(tmp_path / "library"))
    owner = read_json(config)
    assert not (tmp_path / "owner.json").exists()
    assert owner["server"] == "http://127.0.0.1:8001"
    assert main([*args, "--host", "::1", "--port", "9001"]) == 0
    app, options = servers[0]
    assert options["port"] == 9001 and options["host"] == "::1"
    assert not options["debug"] and not options["use_reloader"]
    assert read_json(config) == dict(owner, server="http://[::1]:9001")
    client = app.test_client()
    status = client.get("/_/api/v1/status", headers={"Authorization": "Bearer " + owner["api_key"]}).json
    assert status["revision"] == 1
    assert status["photos"] > status["sources"] > 0
    assert client.get("/keepsakes").status_code == 403
    token = owner["access"]["family"]["token"]
    assert client.get("/keepsakes", query_string={"key": token}, follow_redirects=True).status_code == 200

    manifest = tmp_path / "library/manifest.json"
    write_json(manifest, dict(read_json(manifest), name="My demo", upload_mode="display", max_size=160))
    assert main([*args, "--no-serve", "--host", "0.0.0.0"]) == 0
    assert read_json(config) == owner
    assert b"My demo" in client.get("/").data
    repo = app.extensions["lbx"]
    assert repo.state()["revision"] == 2
    assert json.loads(repo.state()["site"])["upload_mode"] == "display"
    with repo.connect() as db:
        assert db.execute("SELECT count(*) FROM display_sources WHERE max_size=160").fetchone()[0] == status["sources"]


@pytest.mark.parametrize("key", ["", "short"])
def test_serve_requires_owner_credentials_before_creating_data(tmp_path, monkeypatch, key):
    monkeypatch.setenv("LBX_API_KEY", key)
    data = tmp_path / "server"
    assert main(["serve", "--data", str(data)]) == 1
    assert not data.exists()


def test_serve_and_backup_fresh_server(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    data = tmp_path / "server"
    assert main(["init", str(tmp_path / "library")]) == 0
    monkeypatch.setattr("flask.Flask.run", lambda app, **options: None)
    assert main(["--root", "./library", "serve", "--data", "./server"]) == 0
    output = capsys.readouterr().out
    assert f"Server data directory: {data.resolve()}" in output
    assert (data / "lbx.sqlite3").is_file()
    assert "No library has been synced" in output
    backup = tmp_path / "backup.sqlite3"
    assert main(["backup", "--data", str(data), "--output", str(backup)]) == 0
    with sqlite3.connect(backup) as db:
        assert db.execute("SELECT revision FROM state").fetchone()[0] == 0
    live = create_app(data).extensions["lbx"].path
    assert main(["backup", "--data", str(data), "--output", str(live)]) == 1
    assert "must differ" in capsys.readouterr().err
