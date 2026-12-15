"""Check host-specific environment selection without installing dependencies."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    "platform,machine,xdg,override",
    [
        ("Linux", "aarch64", None, None),
        ("Darwin", "arm64", None, None),
        ("Darwin", "arm64", "custom cache", None),
        ("Linux", "x86_64", None, "chosen environment"),
    ],
)
def test_dev_selects_host_environment(tmp_path, platform, machine, xdg, override):
    checkout = tmp_path / "shared source"
    checkout.mkdir()
    launcher = checkout / "dev"
    shutil.copyfile(Path(__file__).parents[1] / "dev", launcher)
    commands = tmp_path / "commands"
    commands.mkdir()
    uv = commands / "uv"
    uv.write_text(
        f"#!{sys.executable}\nimport os,sys,json\n"
        "print(json.dumps({'environment':os.environ['UV_PROJECT_ENVIRONMENT'],"
        "'arguments':sys.argv[1:],'directory':os.getcwd()}))\n"
    )
    uv.chmod(0o755)
    uname = commands / "uname"
    uname.write_text(f'#!/bin/sh\ncase "$1" in -s) echo {platform};; -m) echo {machine};; esac\n')
    uname.chmod(0o755)
    host_home = tmp_path / "host home"
    environment = {k: v for k, v in os.environ.items() if k not in ("UV_PROJECT_ENVIRONMENT", "XDG_CACHE_HOME")}
    environment.update(HOME=str(host_home), PATH=str(commands) + os.pathsep + environment["PATH"])
    if xdg:
        environment["XDG_CACHE_HOME"] = str(tmp_path / xdg)
    if override:
        environment["UV_PROJECT_ENVIRONMENT"] = str(tmp_path / override)
    command = ["lbx", "serve", "--data", "./lbx-library", "--credentials", "./my photos.owner.json"]
    result = subprocess.run(
        ["sh", str(launcher.relative_to(tmp_path)), *command],
        cwd=tmp_path,
        env=environment,
        text=True,
        capture_output=True,
        check=True,
    )
    actual = json.loads(result.stdout)
    selected = Path(actual["environment"])
    assert not selected.is_relative_to(checkout)
    if override:
        assert selected == tmp_path / override
    else:
        cache = tmp_path / xdg if xdg else host_home / ("Library/Caches" if platform == "Darwin" else ".cache")
        assert selected.parent == cache / "lbx/venvs"
        assert selected.name.startswith(f"{platform}-{machine}-")
    assert Path(actual["directory"]).resolve() == tmp_path.resolve()
    assert actual["arguments"] == [
        "run",
        "--project",
        str(checkout.resolve()),
        "--locked",
        "--all-extras",
        "--",
        *command,
    ]
