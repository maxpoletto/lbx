"""Small, dependency-free progress events and terminal rendering."""

import math
import shutil
import sys
import time
from dataclasses import dataclass


@dataclass(frozen=True)
class ProgressEvent:
    phase: str
    completed: int = 0
    total: int | None = None
    bytes_done: int = 0
    bytes_total: int | None = None
    detail: str = ""
    finished: bool = False


def byte_size(value):
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{value:.0f} B"
        value /= 1024


def duration(seconds):
    seconds = max(0, math.ceil(seconds))
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes:02}:{seconds:02}"


class ProgressDisplay:
    """Live bars on a terminal; phase summaries in redirected output.

    ETAs measure only the current phase. Byte totals take precedence over file
    totals because photo sizes vary. A failed phase is never marked complete.
    """

    def __init__(self, *, enabled=True, stream=None, clock=time.monotonic, columns=None):
        self.enabled = enabled
        self.stream = stream if stream is not None else sys.stderr
        self.clock = clock
        self.columns = columns
        self.interactive = self.stream.isatty()
        self.event = None
        self.started = self.last_draw = 0
        self.line_open = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def __call__(self, event):
        if not self.enabled:
            return
        now = self.clock()
        new_phase = self.event is None or self.event.phase != event.phase
        if new_phase:
            self._newline()
            self.started = now
        self.event = event
        if not (new_phase or event.finished or self.interactive and now - self.last_draw >= 0.15):
            return
        self._draw(self._format(event, now))
        self.last_draw = now
        if event.finished:
            self._newline()

    def _format(self, event, now):
        elapsed = max(0, now - self.started)
        width = self.columns or shutil.get_terminal_size(fallback=(100, 24)).columns
        if event.total is None:
            line = f"{event.phase}: {event.completed:,} files, {byte_size(event.bytes_done)}"
        else:
            work = event.bytes_done if event.bytes_total else event.completed
            total = event.bytes_total if event.bytes_total else event.total
            fraction = min(1, max(0, work / total)) if total else int(event.finished)
            counts = f"{event.completed:,}/{event.total:,} files"
            if self.interactive:
                bar_width = 12 if width >= 90 else 8
                if width < 90:
                    counts = f"{event.completed:,}/{event.total:,}"
                filled = int(fraction * bar_width)
                counts = f"[{'#' * filled}{'-' * (bar_width - filled)}] {fraction:5.1%} {counts}"
            line = f"{event.phase}: {counts}"
            if event.bytes_total is not None:
                unit = byte_size(event.bytes_total).split()[-1]
                scale = 1024 ** ("B", "KiB", "MiB", "GiB", "TiB").index(unit)
                line += f", {event.bytes_done / scale:.1f}/{event.bytes_total / scale:.1f} {unit}"
            if event.finished:
                line += f", elapsed {duration(elapsed)}"
            elif elapsed >= 1 and work > 0 and total > work:
                line += f", ETA {duration((total - work) * elapsed / work)}"
        if event.detail:
            detail = " ".join(event.detail.split())
            line += f" — {detail}"
        if self.interactive:
            line = line[:max(1, width - 1)]
        return line

    def _draw(self, line):
        if self.interactive:
            self.stream.write("\r\033[2K" + line)
            self.line_open = True
        else:
            self.stream.write(line + "\n")
        self.stream.flush()

    def _newline(self):
        if self.line_open:
            self.stream.write("\n")
            self.stream.flush()
            self.line_open = False

    def message(self, text):
        if self.enabled:
            self._newline()
            self.stream.write(text + "\n")
            self.stream.flush()

    def close(self):
        if self.enabled and self.event is not None and not self.event.finished:
            line = self._format(self.event, self.clock())
            if self.interactive:
                width = self.columns or shutil.get_terminal_size(fallback=(100, 24)).columns
                line = line[:max(1, width - 11)]
            self._draw(line + " [stopped]")
        self._newline()
        self.event = None
