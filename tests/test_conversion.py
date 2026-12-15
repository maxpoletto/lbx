import threading

import pytest

from conftest import connect_to_test_server
from lbx.cli import main
from lbx.conversion import convert_batch
from lbx.images import display_upload
from lbx.util import LBXError, read_json, write_json
from lbx.web import create_app


def test_parallel_conversions_are_bounded_and_acknowledged_on_main_thread(tmp_path, monkeypatch):
    uploads = [(str(i), tmp_path / f"{i}.jpg") for i in range(8)]
    started, accepted, events = [], [], []
    workers = threading.Barrier(2)
    caller = threading.current_thread()

    def convert(photo, master, bound):
        assert threading.current_thread() is not caller
        assert bound == 2400
        started.append(master)
        if master in {"0", "1"}:
            workers.wait(timeout=5)
        return "sha-" + master, master.encode()

    def send(master, path, sha, payload):
        assert threading.current_thread() is caller
        assert len(started) - len(accepted) <= 2
        assert events[-1].completed == len(accepted)
        assert events[-1].detail == path.name
        assert sha == "sha-" + master and payload == master.encode()
        accepted.append(master)

    monkeypatch.setattr("lbx.conversion.display_upload", convert)
    total = convert_batch(uploads, 2400, 2, events.append, phase="Uploading", on_ready=send)
    assert total == 8
    assert sorted(accepted) == sorted(started) == [m for m, _ in uploads]
    assert events[-1].finished and events[-1].bytes_done == 8


@pytest.mark.parametrize("failure", ["convert", "upload"])
def test_display_failure_never_commits_and_retry_reuses_accepted_jpegs(library, tmp_path, monkeypatch, capsys, failure):
    root, _, credentials = library
    manifest = root / "manifest.json"
    write_json(manifest, dict(read_json(manifest), upload_mode="display"))
    app = create_app(tmp_path / "server", api_key=credentials["api_key"])
    repo = app.extensions["lbx"]
    accepted = []

    def before_upload():
        if failure == "upload" and accepted:
            raise TimeoutError("connection lost")

    def convert(path, master, bound):
        if failure == "convert" and path.name == "fjord.jpg":
            raise LBXError("changed file")
        return display_upload(path, master, bound)

    args = ["sync", str(root), "--jobs", "2"]
    with monkeypatch.context() as mp:
        mp.setattr("lbx.conversion.display_upload", convert)
        calls = connect_to_test_server(mp, app, before_upload, accepted.append)
        assert main(args) == 1
        assert "sync/commit" not in calls
        assert repo.state()["revision"] == 0
        message = capsys.readouterr().err
        expected = "fjord.jpg: changed file" if failure == "convert" else "connection lost"
        assert expected in message

    calls = connect_to_test_server(monkeypatch, app)
    assert main(args) == 0
    assert sum(call.startswith("sources/") for call in calls) == 2 - len(accepted)
    assert repo.state()["revision"] == 1


def test_invalid_jobs_rejected_before_sync(library):
    with pytest.raises(SystemExit) as exc:
        main(["sync", str(library[0]), "-j", "0"])
    assert exc.value.code == 2


def test_benchmark_reuses_sample_without_writes_or_network(library, monkeypatch, capsys):
    root, _, _ = library
    manifest = root / "manifest.json"
    write_json(manifest, dict(read_json(manifest), max_size=240))
    before = {path: path.stat().st_mtime_ns for path in root.rglob("*")}
    trials = {}

    def measured(uploads, bound, jobs, progress, *, phase):
        assert bound == 240
        trials[jobs] = uploads.copy()
        return convert_batch(uploads, bound, jobs, progress, phase=phase)

    monkeypatch.setattr("lbx.benchmark.convert_batch", measured)
    monkeypatch.setattr("lbx.cli.Client.request", lambda *a, **kw: pytest.fail("unexpected server request"))
    assert main(["benchmark", str(root), "--sample", "2", "--jobs", "2", "4", "--no-progress"]) == 0
    assert list(trials) == [1, 2]
    assert trials[1] == trials[2] and len(trials[1]) == 2
    assert before == {path: path.stat().st_mtime_ns for path in root.rglob("*")}
    output = capsys.readouterr()
    assert not output.err and "Photos/s" in output.out and "Suggested" in output.out


def test_benchmark_recommends_smallest_near_peak_pool(library, monkeypatch, capsys):
    root, _, _ = library
    times = iter([0, 1, 1, 11, 11, 20.8])
    monkeypatch.setattr("lbx.benchmark.time.perf_counter", lambda: next(times))
    monkeypatch.setattr("lbx.benchmark.convert_batch", lambda *args, **kwargs: None)
    assert main(["benchmark", str(root), "--jobs", "1", "2"]) == 0
    assert "--jobs 1 " in capsys.readouterr().out
    assert main(["benchmark", str(root), "--sample", "0"]) == 1
    assert "--sample" in capsys.readouterr().err
