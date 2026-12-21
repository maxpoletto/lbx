"""Select a batch of album changes in the same hierarchy as lbx tree."""

from collections import defaultdict
from unicodedata import normalize

from prompt_toolkit.application import Application, get_app
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import Layout, Window
from prompt_toolkit.layout.controls import FormattedTextControl

from .grants import SWITCHES
from .tree import directory_rows, permissions
from .util import LBXError


def search_text(value):
    return normalize("NFC", value.casefold())


class AlbumSelection:
    """Keep pending changes separate from the current filter and existing grants."""

    def __init__(self, edit):
        self.edit = edit
        self.nodes = edit.access.nodes
        self.selected = set()
        self.searchable = {path: search_text(path) for path in edit.access.albums}
        self.refresh()
        self.filter("")

    def refresh(self):
        self.eligible = set()
        self.folders = set()
        self.status = {}
        for path, node in self.nodes.items():
            if not path and self.edit.action not in SWITCHES:
                continue
            status = permissions(node, self.edit.access.keys)
            try:
                change = self.edit.change(path, self.selected)
            except LBXError as exc:
                status += f" · {exc}"
            else:
                if change is not None:
                    targets = self.eligible if node["kind"] == "album" else self.folders
                    targets.add(path)
                elif self.edit.action == "grant":
                    status += " · already granted"
                elif self.edit.action == "remove":
                    status += " · no local grant"
            self.status[path] = status
        self.selected.intersection_update(self.eligible | self.folders)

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
        include_root = not query and self.edit.action in SWITCHES
        self.rows = [(path, label) for path, label in directory_rows(visible) if path or include_root]

    def update_folders(self):
        # Selecting a disabled folder can make its children eligible to enable.
        if self.edit.action == "enable":
            cursor = self.cursor
            self.refresh()
            self.filter(self.query)
            self.cursor = cursor

    def toggle_folder(self):
        if self.rows:
            path, _ = self.rows[self.cursor]
            if path in self.folders:
                self.selected.symmetric_difference_update({path})
                self.update_folders()

    def clear(self):
        self.selected.difference_update(path for path, _ in self.rows)
        self.update_folders()

    def marker(self, path):
        if path in self.folders and path in self.selected:
            return "[F]"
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


def choose_albums(edit):
    view = AlbumSelection(edit)
    if not (view.eligible or view.folders):
        raise LBXError(f"No albums or collections need this change: {edit.label}")
    bindings = KeyBindings()

    def page_size():
        return max(1, get_app().output.get_size().rows - 6)

    def display():
        visible = view.targets[""]
        rows = [
            (
                "bold",
                f"{edit.label[0].upper() + edit.label[1:]}   {len(view.selected)} selected   Filter: {view.query}\n",
            ),
            ("", "↑/↓ or Tab move · Space toggles matching albums · Ctrl-F toggles folder itself [F]\n"),
            ("", "Enter reviews · Ctrl-C cancels\n"),
            ("", f"Type to filter · Ctrl-U clears · Ctrl-A all / Ctrl-N none ({len(visible)} eligible)\n"),
        ]
        size = page_size()
        first = max(0, min(view.cursor - size // 2, len(view.rows) - size))
        for index, (path, label) in enumerate(view.rows[first : first + size], first):
            status = view.status[path]
            if path in view.folders:
                status = "Ctrl-F · " + status
            selectable = view.targets[path] or path in view.folders
            style = "reverse" if index == view.cursor else "" if selectable else "dim"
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

    @bindings.add("c-f")
    def toggle_folder(event):
        view.toggle_folder()

    @bindings.add("c-a")
    def select_all(event):
        view.selected.update(view.targets[""])

    @bindings.add("c-n")
    def select_none(event):
        view.clear()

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
