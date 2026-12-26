"""Progress events and terminal rendering."""

import math
import os
import shutil
import sys
import time
from dataclasses import dataclass

from wcwidth import wcswidth, wcwidth


@dataclass(frozen=True)
class ProgressEvent:
    phase: str
    completed: int = 0
    total: int | None = None
    bytes_done: int = 0
    bytes_total: int | None = None
    detail: str = ""
    finished: bool = False


def quantity(number, noun, plural=None):
    return f"{number:,} {noun if number == 1 else plural or noun + 's'}"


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


def fit_detail(text, space):
    """Keep the filename suffix, measuring terminal cells rather than characters."""
    text = "".join(c if c.isprintable() else " " for c in text)
    if wcswidth(text) <= space:
        return text
    start = len(text)
    while start and space > wcwidth(text[start - 1]):
        start -= 1
        space -= wcwidth(text[start])
    return "…" + text[start:]


class ProgressDisplay:
    """Live bars on a terminal; phase summaries in redirected output.

    ETAs measure only the current phase. Byte totals take precedence over file
    totals because photo sizes vary. A failed phase is never marked complete.
    """

    def __init__(self, *, enabled=True, stream=None, clock=time.monotonic, columns=None, compact=False):
        self.stream = stream if stream is not None else sys.stderr
        self.clock = clock
        self.columns = columns
        self.interactive = self.stream.isatty()
        self.compact = compact
        self.enabled = enabled and (self.interactive or not compact)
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
            if not self.compact:
                self._newline()
            self.started = now
        first_file = event.completed == 0 and event.detail and event.total
        self.event = event
        if not (new_phase or event.finished or self.interactive and (first_file or now - self.last_draw >= 0.15)):
            return
        self._draw(self._format(event, now))
        self.last_draw = now
        if event.finished and not self.compact:
            self._newline()

    def _width(self):
        if self.columns:
            return self.columns
        try:
            return os.get_terminal_size(self.stream.fileno()).columns or 80
        except (AttributeError, OSError):
            return shutil.get_terminal_size().columns

    def _format(self, event, now, *, reserve=0):
        elapsed = max(0, now - self.started)
        width = self._width() - reserve if self.interactive else 0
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
                bar = f"[{'#' * filled}{'-' * (bar_width - filled)}] {fraction:5.1%}"
                counts = f"{bar} {counts}"
            line = f"{event.phase}: {counts}"
            sizes = timing = ""
            if event.bytes_total is not None:
                unit = byte_size(event.bytes_total).split()[-1]
                scale = 1024 ** ("B", "KiB", "MiB", "GiB", "TiB").index(unit)
                sizes = f", {event.bytes_done / scale:.1f}/{event.bytes_total / scale:.1f} {unit}"
            if event.finished:
                timing = f", elapsed {duration(elapsed)}"
            elif elapsed >= 1 and work > 0 and total > work:
                timing = f", ETA {duration((total - work) * elapsed / work)}"
            if event.bytes_total is None and elapsed >= 1 and event.completed:
                rate = f", {event.completed / elapsed:.1f} files/s"
                if not self.interactive or len(line + rate + timing) + (18 if event.detail else 0) < width:
                    timing = rate + timing
            if self.interactive and event.detail and not event.finished:
                # Reserve space for the current file, even on an 80-column terminal.
                if len(line + sizes + timing) + 24 >= width:
                    sizes = ""
                if len(line + timing) + 16 >= width:
                    line = f"{event.phase}: {bar}"
                if len(line + timing) + 12 >= width:
                    timing = ""
            line += sizes + timing
        if event.detail:
            if not self.interactive:
                line += " — " + " ".join(event.detail.split())
            elif width - len(line) > 4:
                line += " — " + fit_detail(event.detail, width - len(line) - 4)
        if self.interactive:
            line = line[: max(1, width - 1)]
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
            if self.compact:
                self._draw(text[: max(1, self._width() - 1)])
            else:
                self._newline()
                self.stream.write(text + "\n")
                self.stream.flush()

    def clear(self):
        if self.line_open:
            self.stream.write("\r\033[2K")
            self.stream.flush()
            self.line_open = False

    def close(self):
        if self.enabled and self.event is not None and not self.event.finished:
            line = self._format(self.event, self.clock(), reserve=len(" [stopped]"))
            self._draw(line + " [stopped]")
        elif self.compact:
            self.clear()
        self._newline()
        self.event = None
