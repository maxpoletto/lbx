"""Terminal selection for a batch of albums."""

from prompt_toolkit.application import Application
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import Layout, Window
from prompt_toolkit.layout.controls import FormattedTextControl

from .util import LBXError


def choose_albums(choices):
    if not choices:
        raise LBXError("No eligible albums. Set private visibility with lbx album first.")
    bindings = KeyBindings()
    selected = set()
    query = ""
    cursor = 0
    matches = choices

    def display():
        rows = [
            ("bold", f"Albums   {len(selected)} selected   Filter: {query}\n"),
            ("", "Type to filter · ↑/↓ or Tab · Space toggles · Enter reviews · Ctrl-C cancels\n"),
        ]
        first = max(0, cursor - 5)
        for index, path in enumerate(matches[first : first + 12], first):
            marker = "[x]" if path in selected else "[ ]"
            rows.append(("reverse" if index == cursor else "", f"{marker} {path}\n"))
        if not matches:
            rows.append(("", "No matches"))
        return rows

    @bindings.add("up")
    @bindings.add("down")
    @bindings.add("tab")
    def move(event):
        nonlocal cursor
        cursor = (cursor + (-1 if event.key_sequence[-1].key == Keys.Up else 1)) % max(1, len(matches))

    @bindings.add(" ")
    def toggle(event):
        if matches:
            selected.symmetric_difference_update([matches[cursor]])

    @bindings.add("enter")
    def accept(event):
        event.app.exit(result=sorted(selected))

    @bindings.add("c-c")
    @bindings.add("c-d")
    def cancel(event):
        event.app.exit(exception=KeyboardInterrupt())

    @bindings.add("backspace")
    @bindings.add("c-u")
    @bindings.add("<any>")
    def search(event):
        nonlocal cursor, query, matches
        if event.data == "\x15":
            query = ""
        elif event.data in ("\x7f", "\x08"):
            query = query[:-1]
        elif event.data.isprintable():
            query += event.data
        cursor = 0
        matches = [path for path in choices if query.casefold() in path.casefold()]

    window = Window(FormattedTextControl(display), wrap_lines=False, always_hide_cursor=True)
    return Application(layout=Layout(window), key_bindings=bindings).run()
