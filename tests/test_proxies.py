"""Opt-in HTTPS tests with unprivileged proxy processes on loopback."""

import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from http.client import HTTPSConnection
from pathlib import Path
from urllib.request import build_opener

import pytest

from lbx.cli import NoRedirects, main
from lbx.images import MAX_UPLOAD_BYTES, source_key
from lbx.util import read_json, write_json
from lbx.video_sync import file_hash

DEPLOY = Path(__file__).parents[1] / "deploy"
pytestmark = pytest.mark.skipif(not os.getenv("LBX_PROXY_TESTS"), reason="Optional HTTPS proxy integration")


def port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


@contextmanager
def service(command, number, work, log):
    with log.open("a") as output:
        process = subprocess.Popen(command, cwd=work, stdout=output, stderr=output)
        try:
            for _ in range(150):
                if process.poll() is not None:
                    pytest.fail(log.read_text())
                try:
                    with socket.create_connection(("127.0.0.1", number), timeout=0.2):
                        break
                except OSError:
                    time.sleep(0.05)
            else:
                pytest.fail("Test server did not start")
            yield
        finally:
            process.terminate()
            process.wait(timeout=15)


def proxy_command(proxy, work, number, backend):
    source = DEPLOY / ("Caddyfile" if proxy == "caddy" else proxy + ".conf")
    text = source.read_text().replace("photos.example.org", "127.0.0.1")
    text = text.replace("/etc/letsencrypt/live/127.0.0.1", str(work))
    text = text.replace("127.0.0.1:8001", f"127.0.0.1:{backend}")
    if proxy == "nginx":
        text = text.replace("listen 443 ssl", f"listen 127.0.0.1:{number} ssl")
        text = f"""daemon off;
pid nginx.pid;
error_log stderr;
events {{}}
http {{
  client_body_temp_path body;
  proxy_temp_path proxy;
  fastcgi_temp_path fastcgi;
  scgi_temp_path scgi;
  uwsgi_temp_path uwsgi;
  {text}
}}
"""
        command = ["nginx", "-p", str(work), "-c", str(work / "proxy.conf"), "-e", "stderr"]
    elif proxy == "apache":
        snippet = (DEPLOY / "apache-proxy.conf").read_text().replace("127.0.0.1:8001", f"127.0.0.1:{backend}")
        (work / "apache-proxy.conf").write_text(snippet)
        text = text.replace("/etc/apache2/lbx/apache-proxy.conf", str(work / "apache-proxy.conf"))
        modules = Path(os.getenv("LBX_APACHE_MODULES", "/usr/lib/apache2/modules"))
        names = ["mpm_event", "authz_core", "ssl", "headers", "proxy", "proxy_http"]
        loads = "\n".join(f"LoadModule {name}_module {modules}/mod_{name}.so" for name in names)
        text = text.replace("*:443", f"127.0.0.1:{number}").replace("/var/log/apache2", str(work))
        text = f"""{loads}
ServerName 127.0.0.1
Listen 127.0.0.1:{number}
PidFile httpd.pid
ErrorLog /dev/stderr
{text}
"""
        command = ["apache2", "-d", str(work), "-f", str(work / "proxy.conf"), "-DFOREGROUND"]
    else:
        text = text.replace("lbx:8001", f"127.0.0.1:{backend}")
        text = text.replace(
            "{$LBX_DOMAIN} {", f"https://127.0.0.1:{number} {{\n    bind 127.0.0.1\n    tls fullchain.pem privkey.pem"
        )
        text = "{\n admin off\n auto_https disable_redirects\n}\n" + text
        command = ["caddy", "run", "--config", str(work / "proxy.conf"), "--adapter", "caddyfile"]
    (work / "proxy.conf").write_text(text)
    return command


@pytest.mark.parametrize("proxy", ["nginx", "apache", "caddy"])
def test_live_https(proxy, library, tmp_path, monkeypatch):
    with tempfile.TemporaryDirectory(dir=tmp_path) as work:
        check_https(proxy, library, Path(work), monkeypatch)


def check_https(proxy, library, tmp_path, monkeypatch):
    root, _, owner = library
    log = tmp_path / "service.log"
    certificate = tmp_path / "fullchain.pem"
    monkeypatch.setenv("SSL_CERT_FILE", str(certificate))
    monkeypatch.setenv("LBX_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("LBX_PROXY_HOPS", "1")
    monkeypatch.setenv("LBX_API_KEY", owner["api_key"])
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("PYTHONPATH", str(DEPLOY.parent))
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
            "-keyout",
            "privkey.pem",
            "-out",
            certificate,
        ],
        cwd=tmp_path,
        check=True,
        stderr=subprocess.DEVNULL,
    )
    # urllib captures its trust store when constructing an HTTPS handler.
    monkeypatch.setattr("lbx.cli.urlopen", build_opener(NoRedirects).open)
    backend = port()
    gunicorn = [sys.executable, "-m", "gunicorn", "--bind", f"127.0.0.1:{backend}", "lbx.web:create_app()"]
    with service(gunicorn, backend, tmp_path, log):
        number = port()
        url = f"https://127.0.0.1:{number}"
        command = proxy_command(proxy, tmp_path, number, backend)
        with service(command, number, tmp_path, log):

            def get(path, cookie="", **headers):
                client = HTTPSConnection(
                    "127.0.0.1", number, context=ssl.create_default_context(cafile=certificate), timeout=10
                )
                client.request(
                    "GET",
                    path,
                    headers={
                        **headers,
                        "Cookie": cookie,
                        "X-Forwarded-Proto": "http",
                        "X-Forwarded-Host": "wrong.example",
                    },
                )
                response = client.getresponse()
                body = response.read()
                client.close()
                return response, body

            # A valid JPEG with padding exercises the complete HTTP upload limit.
            with (root / "trips/norway/fjord.jpg").open("ab") as image:
                image.truncate(MAX_UPLOAD_BYTES)
            with_video = shutil.which("ffmpeg") and shutil.which("ffprobe")
            if with_video:
                manifest = root / "manifest.json"
                write_json(
                    manifest, dict(read_json(manifest), sync=["photos", "videos"], video={"upload_mode": "original"})
                )
                movie = root / "private/family/wave.mp4"
                subprocess.run(
                    [
                        "ffmpeg",
                        "-v",
                        "error",
                        "-f",
                        "lavfi",
                        "-i",
                        "testsrc2=size=320x180:duration=2",
                        "-c:v",
                        "mpeg4",
                        str(movie),
                    ],
                    check=True,
                )
                # Put a large free-space box after the streams. The original
                # must cross the proxy in chunks, with every byte intact.
                with movie.open("ab") as stream:
                    stream.write(MAX_UPLOAD_BYTES.to_bytes(4, "big") + b"free")
                    stream.truncate(stream.tell() + MAX_UPLOAD_BYTES - 8)
            sync = ["sync", str(root), "--server", url, "--no-progress"]
            assert get("/_/health")[0].status == 200
            assert main(sync) == 0
            response, body = get("/_/raw/trips/norway/fjord.jpg?size=thumb")
            assert response.status == 200 and body.startswith(b"\xff\xd8")
            assert get("/_/raw/private/family/secret.jpg")[0].status == 404
            assert main(["--server", url, "tree", "--summary"]) == 0
            path = "/private/family"
            keys = [key["token"] for key in owner["access"].values()]
            response, _ = get(path + "?key=" + "&key=".join(keys))
            assert response.status == 303 and response.headers["Location"] == path
            cookie = response.headers["Set-Cookie"]
            assert "Secure" in cookie and "HttpOnly" in cookie
            cookie = cookie.split(";")[0]
            response, data = get(path + "?tiles=1", cookie)
            assert response.status == 200
            entries = json.loads(data)["photos"]
            download = next(entry["download"] for entry in entries if entry["filename"] == "secret.jpg")
            if with_video:
                digest = file_hash(movie)
                assert file_hash(tmp_path / "data/objects" / source_key(digest)) == digest
                playback = next(entry["playback"] for entry in entries if "playback" in entry)
                assert get(playback, Range="bytes=4-7")[0].status == 404
                response, payload = get(playback, cookie, Range="bytes=4-7")
                assert response.status == 206 and payload == b"ftyp"
                assert response.headers["Content-Range"].startswith("bytes 4-7/")
            assert get(download)[0].status == 404
            response, _ = get(download, cookie)
            assert response.status == 200 and "no-store" in response.headers["Cache-Control"]
            assert main(["--root", str(root), "access", "revoke", "inner", "--apply"]) == 0
            assert get(download, cookie)[0].status == 200
            assert main(sync) == 0
            assert get(download, cookie)[0].status == 404
            if with_video:
                assert get(playback, cookie, Range="bytes=4-7")[0].status == 404
    for logfile in tmp_path.glob("*.log"):
        for secret in (*keys, owner["api_key"], cookie):
            assert secret not in logfile.read_text()
