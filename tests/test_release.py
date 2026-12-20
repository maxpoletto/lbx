import tomllib
from pathlib import Path

import pytest

from lbx.cli import main

ROOT = Path(__file__).parents[1]


def test_version_matches_locked_package(capsys):
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    package = next(p for p in lock["package"] if p["name"] == "lbx")
    assert package["version"] == project["version"]
    with pytest.raises(SystemExit) as result:
        main(["--version"])
    assert result.value.code == 0
    assert capsys.readouterr().out.strip() == "lbx " + project["version"]
