"""Select a batch of album changes in the same hierarchy as lbx tree."""

from collections import defaultdict
from unicodedata import normalize

from prompt_toolkit.application import Application, get_app
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import Layout, Window
from prompt_toolkit.layout.controls import FormattedTextControl

from .grants import check_key, updated_group
from .tree import directory_rows, permissions
from .util import LBXError


def search_text(value):
    return normalize("NFC", value.casefold())


class AlbumSelection:
    """Keep pending changes separate from the current filter and existing grants."""

    def __init__(self, access, action, name):
        check_key(access, action, name)
        self.nodes = access.nodes
        self.eligible = set()
        self.selected = set()
        self.status = {}
        self.searchable = {path: search_text(path) for path in access.albums}
        for path in self.searchable:
            status = permissions(self.nodes[path], access.keys)
            try:
                group = updated_group(access, action, name, path)
            except LBXError as exc:
                if self.nodes[path]["enabled"]:
                    status += f" · {exc}"
            else:
                if group is not None:
                    self.eligible.add(path)
                elif action == "grant":
                    status += " · already granted"
                else:
                    status += " · no local grant"
            self.status[path] = status
        self.filter("")

    def filter(self, query):
        self.query = query
        self.cursor = 0
        needle = search_text(query)
        visible = {"": self.nodes[""]}
        self.targets = defaultdict(set)
        for album, text in self.searchable.items():
            if needle not in text:
                continue
            path = album
            while path is not None:
                node = self.nodes[path]
                visible[path] = node
                if album in self.eligible:
                    self.targets[path].add(album)
                path = node["parent"]
        self.rows = [(path, label) for path, label in directory_rows(visible) if path]

    def marker(self, path):
        targets = self.targets[path]
        if not targets:
            return " · "
        if targets <= self.selected:
            return "[x]"
        return "[ ]" if targets.isdisjoint(self.selected) else "[-]"

    def toggle(self):
        if self.rows:
            path, _ = self.rows[self.cursor]
            targets = self.targets[path]
            if targets <= self.selected:
                self.selected.difference_update(targets)
            else:
                self.selected.update(targets)


def choose_albums(access, action, name):
    view = AlbumSelection(access, action, name)
    if not view.eligible:
        raise LBXError(f"No enabled albums need this change for {name}. Check lbx access show --key {name}.")
    bindings = KeyBindings()

    def page_size():
        return max(1, get_app().output.get_size().rows - 5)

    def display():
        visible = view.targets[""]
        rows = [
            ("bold", f"{action.capitalize()} {name}   {len(view.selected)} selected   Filter: {view.query}\n"),
            ("", "↑/↓ or Tab move · Space toggles album or folder · Enter reviews · Ctrl-C cancels\n"),
            ("", f"Type to filter · Ctrl-U clears · Ctrl-A all / Ctrl-N none ({len(visible)} eligible)\n"),
        ]
        size = page_size()
        first = max(0, min(view.cursor - size // 2, len(view.rows) - size))
        for index, (path, label) in enumerate(view.rows[first : first + size], first):
            status = view.status.get(path, f"{len(view.targets[path])} eligible")
            style = "reverse" if index == view.cursor else "" if view.targets[path] else "dim"
            rows.append((style, f"{view.marker(path)} {label}  {status}\n"))
        if view.rows:
            path, _ = view.rows[view.cursor]
            rows.append(("bold", path))
        else:
            rows.append(("", "No matches"))
        return rows

    @bindings.add("up")
    @bindings.add("down")
    @bindings.add("tab")
    @bindings.add("pageup")
    @bindings.add("pagedown")
    @bindings.add("home")
    @bindings.add("end")
    def move(event):
        key = event.key_sequence[-1].key
        last = len(view.rows) - 1
        if key in (Keys.Home, Keys.End):
            view.cursor = 0 if key == Keys.Home else max(0, last)
        elif key in (Keys.PageUp, Keys.PageDown):
            delta = -page_size() if key == Keys.PageUp else page_size()
            view.cursor = max(0, min(view.cursor + delta, last))
        else:
            view.cursor = (view.cursor + (-1 if key == Keys.Up else 1)) % max(1, len(view.rows))

    @bindings.add(" ")
    def toggle(event):
        view.toggle()

    @bindings.add("c-a")
    def select_all(event):
        view.selected.update(view.targets[""])

    @bindings.add("c-n")
    def select_none(event):
        view.selected.difference_update(view.targets[""])

    @bindings.add("enter")
    def accept(event):
        event.app.exit(result=sorted(view.selected))

    @bindings.add("c-c")
    @bindings.add("c-d")
    def cancel(event):
        event.app.exit(exception=KeyboardInterrupt())

    @bindings.add("backspace")
    @bindings.add("c-u")
    @bindings.add("<any>")
    def search(event):
        if event.data == "\x15":
            view.filter("")
        elif event.data in ("\x7f", "\x08"):
            view.filter(view.query[:-1])
        elif event.data.isprintable():
            view.filter(view.query + event.data)

    window = Window(FormattedTextControl(display), wrap_lines=False, always_hide_cursor=True)
    return Application(layout=Layout(window), key_bindings=bindings, full_screen=True).run()
