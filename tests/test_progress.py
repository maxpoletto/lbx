import io
import hashlib
import os
import shutil

import pytest
from wcwidth import wcswidth

from lbx.progress import ProgressDisplay, ProgressEvent
from lbx.library import LibraryValidationError, scan
from lbx.cli import main
from lbx.util import LBXError, read_json, write_json
from conftest import photo


class Terminal(io.StringIO):
    def isatty(self):
        return True


def test_eta_weights_bytes_and_resets_for_each_phase():
    stream = Terminal()
    now = [0.0]
    display = ProgressDisplay(stream=stream, clock=lambda: now[0], columns=160)
    display(ProgressEvent("Hashing", total=2, bytes_total=100))
    now[0] = 2.0
    display(ProgressEvent("Hashing", completed=1, total=2, bytes_done=25, bytes_total=100))
    assert "25.0%" in stream.getvalue()
    assert "ETA 00:06" in stream.getvalue()  # Half the files, only a quarter of the bytes.
    now[0] = 100.0
    display(ProgressEvent("Uploading", total=2, bytes_total=100))
    last = stream.getvalue().split("\r")[-1]
    assert "ETA" not in last
    now[0] = 102.0
    display(ProgressEvent("Uploading", completed=1, total=2, bytes_done=50, bytes_total=100))
    assert "ETA 00:02" in stream.getvalue().split("\r")[-1]


def test_redirected_output_has_only_phase_start_and_finish():
    stream = io.StringIO()
    with ProgressDisplay(stream=stream) as display:
        for count in range(100):
            display(ProgressEvent("Hashing", count, 100, count, 100))
        display(ProgressEvent("Hashing", 100, 100, 100, 100, finished=True))
    lines = stream.getvalue().splitlines()
    assert len(lines) == 2
    assert "100/100 files" in lines[-1]
    assert "\r" not in stream.getvalue()
    assert "\033" not in stream.getvalue()


def test_disabled_progress_writes_nothing():
    stream = Terminal()
    with ProgressDisplay(stream=stream, enabled=False) as display:
        display(ProgressEvent("Hashing", 1, 2))
        display.message("Publishing metadata")
    assert stream.getvalue() == ""


def test_failed_phase_is_stopped_without_claiming_completion():
    stream = Terminal()
    with pytest.raises(OSError):
        with ProgressDisplay(stream=stream, columns=160) as display:
            display(ProgressEvent("Hashing", 2, 10, 20, 100))
            raise OSError("Disk disconnected")
    assert "[stopped]" in stream.getvalue()
    assert "100.0%" not in stream.getvalue()
    assert stream.getvalue().endswith("\n")


def test_unknown_discovery_total_has_no_percentage_or_eta():
    stream = Terminal()
    with ProgressDisplay(stream=stream, columns=80) as display:
        display(ProgressEvent("Inventory", 120, bytes_done=1024, detail="20 directories"))
    assert "120 files" in stream.getvalue()
    assert "20 directories" in stream.getvalue()
    assert "ETA" not in stream.getvalue()
    assert "%" not in stream.getvalue()


def test_zero_work_finishes_and_does_not_divide_by_zero():
    stream = Terminal()
    with ProgressDisplay(stream=stream, columns=80) as display:
        display(ProgressEvent("Hashing", total=0, bytes_total=0))
        display(ProgressEvent("Hashing", total=0, bytes_total=0, finished=True))
    assert "100.0%" in stream.getvalue()
    assert "ETA" not in stream.getvalue()


@pytest.mark.parametrize("phase", ["Hashing", "Uploading", "Verifying"])
def test_eta_is_visible_on_an_80_column_terminal(phase):
    stream = Terminal()
    now = [0.0]
    display = ProgressDisplay(stream=stream, columns=80, clock=lambda: now[0])
    display(ProgressEvent(phase, total=30645, bytes_total=200 * 1024 ** 3))
    now[0] = 5400.0
    display(ProgressEvent(phase, 15300, 30645, 100 * 1024 ** 3, 200 * 1024 ** 3,
                          detail="a very long filename" * 20))
    line = stream.getvalue().split("\033[2K")[-1]
    assert "ETA 1:30:00" in line
    assert len(line) < 80


def test_inventory_finishes_before_hashing_and_excludes_filtered_files(library, monkeypatch):
    root, _, credentials = library
    path = root / "trips/norway/manifest.json"
    write_json(path, dict(read_json(path), filter=["exclude:filtered*"]))
    photo(root / "trips/norway/filtered.JPG")
    (root / "notes.txt").write_text("Ignored", encoding="utf-8")
    events = []
    digest = hashlib.file_digest

    def checked_digest(*args, **kwargs):
        assert any(event.phase == "Inventory" and event.finished for event in events)
        return digest(*args, **kwargs)

    monkeypatch.setattr("lbx.library.hashlib.file_digest", checked_digest)
    _, files, _ = scan(root, credentials, progress=events.append)
    size = sum(path.stat().st_size for path in files.values())
    inventory = next(event for event in events if event.phase == "Inventory" and event.finished)
    hashing = events[-1]
    assert inventory.completed == inventory.total == 2
    assert inventory.bytes_done == inventory.bytes_total == size
    assert hashing.phase == "Hashing" and hashing.finished
    assert hashing.completed == hashing.total == 2
    assert hashing.bytes_done == hashing.bytes_total == size


def test_cached_files_do_not_count_toward_hash_work(library, monkeypatch):
    root, _, credentials = library
    original, _, _ = scan(root, credentials)

    def no_hash(*args, **kwargs):
        pytest.fail("Cached files were read again")

    monkeypatch.setattr("lbx.library.hashlib.file_digest", no_hash)
    events = []
    snapshot, _, _ = scan(root, credentials, progress=events.append)
    assert snapshot == original
    assert events[-1].phase == "Hashing" and events[-1].finished
    assert events[-1].total == events[-1].bytes_total == 0
    assert "2 cached files" in events[-1].detail


def test_rehash_counts_cached_sources_as_read_work(library):
    root, _, credentials = library
    _, files, _ = scan(root, credentials)
    events = []
    scan(root, credentials, rehash=True, progress=events.append)
    assert events[-1].total == 2
    assert events[-1].bytes_total == sum(path.stat().st_size for path in files.values())
    assert "0 cached files" in events[-1].detail


def test_change_after_inventory_cannot_reuse_a_stale_cached_hash(library):
    root, _, credentials = library
    scan(root, credentials)
    cache = root / ".lbx/hash-cache.json"
    before = cache.read_bytes()
    target = root / "trips/norway/fjord.jpg"
    events = []

    def update_after_inventory(event):
        events.append(event)
        if event.phase == "Inventory" and event.finished:
            stat = target.stat()
            os.utime(target, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))

    with pytest.raises(LibraryValidationError, match="changed after inventory"):
        scan(root, credentials, progress=update_after_inventory)
    assert cache.read_bytes() == before
    assert not any(event.phase == "Hashing" and event.finished for event in events)


def test_invalid_tree_has_no_hashing_progress(library):
    root, _, credentials = library
    photo(root / "trips/loose.jpg")
    events = []
    with pytest.raises(LibraryValidationError):
        scan(root, credentials, progress=events.append)
    assert events[-1].phase == "Inventory" and events[-1].finished
    assert not any(event.phase == "Hashing" for event in events)


@pytest.mark.parametrize("disabled", [False, True])
def test_doctor_progress_stays_on_stderr_and_can_be_disabled(library, capsys, disabled):
    root, _, _ = library
    arguments = ["doctor", str(root)] + (["--no-progress"] if disabled else [])
    assert main(arguments) == 0
    output = capsys.readouterr()
    assert "Library valid:" in output.out
    assert "Inventory" not in output.out
    if disabled:
        assert output.err == ""
    else:
        assert "Inventory" in output.err and "Hashing" in output.err


def connect_to_test_server(monkeypatch, app, before_upload=None, after_upload=None):
    from lbx.cli import Client

    client = app.test_client()
    calls = []

    def request(self, method, endpoint, value=None, *, raw=None):
        calls.append(endpoint)
        if method == "PUT" and before_upload:
            before_upload()
        response = client.open("/_/api/v1/" + endpoint, method=method,
                               json=value if raw is None else None, data=raw,
                               headers={"Authorization": "Bearer owner-" + "x" * 40})
        if response.status_code >= 400:
            raise LBXError(response.json["error"])
        if method == "PUT" and after_upload:
            after_upload(raw)
        return response.json

    monkeypatch.setattr(Client, "request", request)
    return calls


def record_progress(monkeypatch):
    events = []
    stream = io.StringIO()

    class Recorder(ProgressDisplay):
        def __call__(self, event):
            events.append(event)
            super().__call__(event)

    display = Recorder(stream=stream)
    monkeypatch.setattr("lbx.cli.ProgressDisplay", lambda **kwargs: display)
    return events, stream


def test_upload_progress_counts_unique_missing_bytes_after_acknowledgement(library, deployed, monkeypatch):
    root, _, _ = library
    app, repo, _ = deployed
    new_photo = root / "trips/norway/new.jpg"
    photo(new_photo, "orange")
    shutil.copyfile(new_photo, new_photo.with_name("duplicate.jpg"))
    events, stream = record_progress(monkeypatch)
    acknowledged = []

    def before_upload():
        assert not any(event.phase == "Uploading" and event.completed > 0 for event in events)

    connect_to_test_server(monkeypatch, app, before_upload, acknowledged.append)
    assert main(["sync", str(root)]) == 0
    uploads = [event for event in events if event.phase == "Uploading"]
    assert len(acknowledged) == 1
    assert uploads[0].total == uploads[-1].completed == 1
    assert uploads[0].bytes_total == uploads[-1].bytes_done == len(acknowledged[0]) == new_photo.stat().st_size
    assert uploads[-1].finished
    assert "Checking server inventory" in stream.getvalue()
    assert "Publishing metadata" in stream.getvalue()
    assert repo.state()["revision"] == 2


def test_failed_upload_preserves_partial_progress_and_does_not_publish(library, deployed, monkeypatch, capsys):
    root, _, _ = library
    app, repo, _ = deployed
    photo(root / "trips/norway/new-one.jpg", "orange")
    photo(root / "trips/norway/new-two.jpg", "green")
    events, stream = record_progress(monkeypatch)
    accepted = []

    def before_upload():
        if accepted:
            raise LBXError("Simulated upload disconnection")

    calls = connect_to_test_server(monkeypatch, app, before_upload, accepted.append)
    assert main(["sync", str(root)]) == 1
    uploads = [event for event in events if event.phase == "Uploading"]
    assert len(accepted) == 1
    assert uploads[-1].completed == 1 and uploads[-1].total == 2
    assert not any(event.finished for event in uploads)
    assert "[stopped]" in stream.getvalue()
    assert "Publishing metadata" not in stream.getvalue()
    assert "sync/commit" not in calls
    assert repo.state()["revision"] == 1
    assert str(root / "trips/norway" / uploads[-1].detail) in capsys.readouterr().err


def test_verification_progress_counts_unique_sources_after_decoding(library, monkeypatch):
    from lbx import images

    root, _, _ = library
    source = root / "trips/norway/fjord.jpg"
    shutil.copyfile(source, source.with_name("duplicate.jpg"))
    events, _ = record_progress(monkeypatch)
    decoded = []
    inspect = images.inspect_image

    def inspected(stream):
        result = inspect(stream)
        decoded.append(stream.name)
        return result

    monkeypatch.setattr(images, "inspect_image", inspected)
    assert main(["doctor", str(root), "--verify-images"]) == 0
    verification = [event for event in events if event.phase == "Verifying"]
    assert len(decoded) == verification[-1].completed == verification[-1].total == 2
    assert verification[-1].finished
    assert verification[-1].bytes_done == source.stat().st_size + (root / "private/family/secret.jpg").stat().st_size


def test_sync_can_disable_all_progress_including_server_status(library, deployed, monkeypatch, capsys):
    root, _, _ = library
    app, _, _ = deployed
    connect_to_test_server(monkeypatch, app)
    assert main(["sync", str(root), "--no-progress"]) == 0
    output = capsys.readouterr()
    assert "Already up to date" in output.out
    assert output.err == ""


def test_dry_run_counts_missing_and_retained_originals(library, deployed, monkeypatch, capsys):
    root, _, _ = library
    app, repo, snapshot = deployed
    calls = connect_to_test_server(monkeypatch, app)
    cache = root / ".lbx/hash-cache.json"
    before = cache.read_bytes()
    album = root / "trips/norway"
    existing = (album / "fjord.jpg").stat().st_size
    removed = root / "private/family/secret.jpg"
    retained = existing + removed.stat().st_size
    removed.unlink()
    new = album / "new.jpg"
    photo(new, "orange")
    shutil.copyfile(new, album / "duplicate.jpg")
    added = new.stat().st_size

    def check(missing):
        assert main(["sync", str(root), "--dry-run", "--no-progress"]) == 0
        lines = capsys.readouterr().out.splitlines()
        assert any("Originals to upload" in line and f"({missing:,} bytes)" in line for line in lines)
        assert any("Server originals after sync" in line and f"({retained + added:,} bytes)" in line for line in lines)
        assert cache.read_bytes() == before
        assert repo.state()["revision"] == 1

    check(added)
    # A previously uploaded object awaiting publication already occupies space.
    repo.upload(hashlib.sha256(new.read_bytes()).hexdigest(), io.BytesIO(new.read_bytes()), added)
    check(0)
    # The database still knows this source, but its object needs to be replaced.
    from lbx.images import source_key
    source = next(item for item in snapshot["media"] if item["filename"] == "fjord.jpg")
    (repo.storage.root / source_key(source["source_hash"])).unlink()
    check(existing)
    assert calls == ["sync/negotiate"] * 3


def test_sync_reuses_one_terminal_line_and_shows_active_file(library, deployed, monkeypatch, capsys):
    root, _, _ = library
    app, _, _ = deployed
    name = "山" * 40 + "-IMG_0123.jpg"
    photo(root / "trips/norway" / name, "orange")
    terminal = Terminal()
    monkeypatch.setattr("sys.stderr", terminal)
    monkeypatch.setattr("shutil.get_terminal_size", lambda: os.terminal_size((80, 24)))

    def before_upload():
        last = terminal.getvalue().split("\033[2K")[-1]
        assert "Uploading" in last and "0.0%" in last
        assert last.endswith("IMG_0123.jpg")

    connect_to_test_server(monkeypatch, app, before_upload)
    assert main(["sync", str(root)]) == 0
    output = terminal.getvalue()
    assert "\n" not in output
    assert all(wcswidth(line) < 80 for line in output.split("\r\033[2K"))
    assert output.endswith("\r\033[2K")
    assert "Publishing metadata" in output
    assert capsys.readouterr().out.splitlines() == ["Synced. Server revision 2."]


def test_sync_redirected_output_and_verbose_details(library, deployed, monkeypatch, capsys):
    root, _, _ = library
    app, _, _ = deployed
    connect_to_test_server(monkeypatch, app)
    (root / "notes.txt").touch()
    (root / "more.txt").touch()
    assert main(["sync", str(root)]) == 0
    output = capsys.readouterr()
    assert "Already up to date" in output.out
    assert "2 warnings" in output.err and "--verbose" in output.err
    assert len(output.err.splitlines()) == 1
    new = root / "trips/norway/orange.jpg"
    photo(new, "orange")
    assert main(["sync", str(root), "-v"]) == 0
    output = capsys.readouterr()
    assert "source uploads" in output.out
    assert "notes.txt" in output.err and "more.txt" in output.err
    assert str(new) in output.err and "Publishing metadata" in output.err
    assert "\r" not in output.err

    new.unlink()
    assert main(["sync", str(root), "--dry-run"]) == 0
    output = capsys.readouterr()
    assert "-1 photographs" in output.out and "notes.txt" in output.err
    assert main(["sync", str(root)]) == 1
    output = capsys.readouterr()
    assert "-1 photographs" in output.out and "--prune" in output.err
