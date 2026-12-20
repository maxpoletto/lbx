"""Build and smoke-test a target-specific, offline LBX server bundle."""

import argparse
import hashlib
import json
import platform
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(*args, cwd=ROOT):
    subprocess.run(args, cwd=cwd, check=True)


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def build(bundle, extras, revision):
    wheels = bundle / "wheels"
    wheels.mkdir()
    requirements = bundle / "requirements.txt"
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    options = [arg for extra in extras for arg in ("--extra", extra)]
    run(
        "uv",
        "export",
        "--locked",
        "--no-dev",
        "--no-emit-project",
        "--no-header",
        "--no-annotate",
        "--quiet",
        *options,
        "-o",
        requirements,
    )
    run(
        sys.executable,
        "-m",
        "pip",
        "download",
        "--only-binary=:all:",
        "--require-hashes",
        "--dest",
        wheels,
        "-r",
        requirements,
    )
    # Build from the source archive to keep stale build/lib files out of the wheel.
    run("uv", "build", "--sdist", "--wheel", "--out-dir", wheels)
    for archive in wheels.glob("*.tar.gz"):
        archive.unlink()
    (wheel,) = wheels.glob("lbx-*.whl")
    with requirements.open("a") as output:
        output.write(f"\nlbx[{','.join(extras)}]=={version} --hash=sha256:{sha256(wheel)}\n")
    metadata = {
        "version": version,
        "revision": revision,
        "python": platform.python_version(),
        "target": platform.platform(),
        "extras": extras,
        "sha256": {item.name: sha256(item) for item in [requirements, *sorted(wheels.glob("*.whl"))]},
    }
    (bundle / "release.json").write_text(json.dumps(metadata, indent=2) + "\n")
    return version


def verify(bundle, version):
    # Run outside the checkout so imports and package assets come from the wheel.
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        scripts = work / "env/bin"
        run(sys.executable, "-m", "venv", work / "env")
        run(
            scripts / "python",
            "-m",
            "pip",
            "install",
            "--no-index",
            "--require-hashes",
            "--find-links",
            bundle / "wheels",
            "-r",
            bundle / "requirements.txt",
            cwd=work,
        )
        run(scripts / "python", "-m", "pip", "check", cwd=work)
        reported = subprocess.check_output([scripts / "lbx", "--version"], text=True, cwd=work)
        if reported.strip() != f"lbx {version}":
            raise RuntimeError("Installed version differs from the release")
        run(
            scripts / "python",
            "-c",
            "from PIL import features; assert features.check('jpg') and features.check('webp')",
            cwd=work,
        )
        run(scripts / "lbx", "demo", "--no-serve", cwd=work)
        backup = work / "restore/lbx.sqlite3"
        backup.parent.mkdir()
        run(scripts / "lbx", "backup", "--data", ".demo/server", "--output", backup, cwd=work)
        run(scripts / "lbx", "tree", "--data", backup.parent, "--summary", cwd=work)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New output directory")
    parser.add_argument("--s3", action="store_true", help="Include S3 support")
    parser.add_argument("--revision", required=True, help="Source revision recorded in release.json")
    args = parser.parse_args()
    target = args.output.resolve()
    if target.exists():
        parser.error(f"Output already exists: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temporary:
        bundle = Path(temporary) / "bundle"
        bundle.mkdir()
        version = build(bundle, ["server", "s3"] if args.s3 else ["server"], args.revision)
        verify(bundle, version)
        bundle.rename(target)


if __name__ == "__main__":
    main()
