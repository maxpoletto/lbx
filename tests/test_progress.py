import io

import pytest

from lbx.progress import ProgressDisplay, ProgressEvent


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


def test_eta_is_visible_on_an_80_column_terminal():
    stream = Terminal()
    now = [0.0]
    display = ProgressDisplay(stream=stream, columns=80, clock=lambda: now[0])
    display(ProgressEvent("Hashing", total=30645, bytes_total=200 * 1024 ** 3))
    now[0] = 600.0
    display(ProgressEvent("Hashing", 15300, 30645, 100 * 1024 ** 3, 200 * 1024 ** 3,
                          detail="a very long filename" * 20))
    line = stream.getvalue().split("\033[2K")[-1]
    assert "ETA 10:00" in line
    assert len(line) < 80
