"""The Files tab as a folder tree, and the dialog that picks which folders of a big repo to download."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView, QLabel,
                               QLineEdit, QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from ..config import CAD_SUFFIXES
from ..gitops import TOP_FILES

FILE = Qt.UserRole
FOLDER = Qt.UserRole + 1
TOTAL = Qt.UserRole + 2


def _size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


def _build(tree: QTreeWidget, files: list[dict], make_file) -> dict[str, QTreeWidgetItem]:
    """Folder nodes for every path, files under them. Returns folder path -> item."""
    folders: dict[str, QTreeWidgetItem] = {}

    def folder(path: str) -> QTreeWidgetItem | QTreeWidget:
        if not path:
            return tree.invisibleRootItem()
        if path not in folders:
            parent_path, _, name = path.rpartition("/")
            it = QTreeWidgetItem(folder(parent_path), [name])
            it.setData(0, FOLDER, path)
            it.setData(0, TOTAL, 0)
            folders[path] = it
        return folders[path]

    for f in files:
        parent_path, _, name = f["path"].rpartition("/")
        make_file(folder(parent_path), name, f)
        p = parent_path
        while p:
            it = folders[p]
            it.setData(0, TOTAL, int(it.data(0, TOTAL) or 0) + int(f.get("size") or 0))
            p = p.rpartition("/")[0]
    return folders


class FileTree(QWidget):
    """Search box + folder tree: File, Size, State, Locked by."""
    selected = Signal()
    activated = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.search = QLineEdit(placeholderText="Search files…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["File", "Size", "State", "Locked by"])
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.tree.setAlternatingRowColors(True)
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree.setUniformRowHeights(True)
        self.tree.setTextElideMode(Qt.ElideMiddle)
        for c in (1, 2, 3):
            self.tree.header().setSectionResizeMode(c, QHeaderView.ResizeToContents)
        self.tree.itemSelectionChanged.connect(self.selected.emit)
        self.tree.itemDoubleClicked.connect(lambda it, _c: self.activated.emit() if it.data(0, FILE) else None)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.addWidget(self.search)
        lay.addWidget(self.tree)

    def clear(self):
        self.tree.clear()

    def fill(self, files: list[dict], locks: list[dict], my_login: str, cloned: bool) -> None:
        by_path = {l["path"]: l["owner"] for l in locks}
        open_paths = {it.data(0, FOLDER) for it in self._all() if it.data(0, FOLDER) and it.isExpanded()}
        self.tree.clear()

        def make_file(parent, name, f):
            owner = by_path.get(f["path"], "")
            state = "changed" if f["modified"] else ("" if f["local"] else ("not downloaded" if cloned else "on server"))
            it = QTreeWidgetItem(parent, [name, _size(int(f["size"] or 0)), state, owner])
            it.setData(0, FILE, f)
            if Path(name).suffix.lower() in CAD_SUFFIXES:
                fn = it.font(0)
                fn.setBold(True)
                it.setFont(0, fn)
            if owner:
                it.setForeground(3, QBrush(QColor("#2e9d4a" if owner == my_login else "#d64545")))
            if not f["local"]:
                it.setForeground(0, QBrush(QColor("#8a93a0")))

        folders = _build(self.tree, files, make_file)
        for path, it in folders.items():
            it.setText(1, _size(int(it.data(0, TOTAL) or 0)))
            kids = [f for f in files if f["path"].startswith(path + "/")]
            local = sum(1 for f in kids if f["local"])
            it.setText(2, "" if local == len(kids) else ("not downloaded" if local == 0 else f"{local} of {len(kids)} here"))
            if local == 0:
                it.setForeground(0, QBrush(QColor("#8a93a0")))
            it.setExpanded(path in open_paths or (len(folders) <= 3 and "/" not in path))
        self.tree.resizeColumnToContents(1)
        self.tree.resizeColumnToContents(2)
        self._filter(self.search.text())

    def _all(self):
        out, stack = [], [self.tree.invisibleRootItem()]
        while stack:
            it = stack.pop()
            for i in range(it.childCount()):
                out.append(it.child(i))
                stack.append(it.child(i))
        return out

    def _filter(self, text: str):
        text = text.strip().lower()

        def walk(it: QTreeWidgetItem) -> bool:
            show_any = False
            for i in range(it.childCount()):
                c = it.child(i)
                if c.data(0, FILE):
                    show = not text or text in c.data(0, FILE)["path"].lower()
                else:
                    show = walk(c) or (bool(text) and text in (c.data(0, FOLDER) or "").lower())
                    if text and show:
                        c.setExpanded(True)
                c.setHidden(not show)
                show_any |= show
            return show_any
        walk(self.tree.invisibleRootItem())

    def selected_files(self) -> list[dict]:
        return [it.data(0, FILE) for it in self.tree.selectedItems() if it.data(0, FILE)]

    def selected_folders(self) -> list[str]:
        return [it.data(0, FOLDER) for it in self.tree.selectedItems() if it.data(0, FOLDER)]

    def select_first(self, suffixes: tuple[str, ...]) -> None:
        for it in self._all():
            f = it.data(0, FILE)
            if f and f["local"] and Path(f["path"]).suffix.lower() in suffixes:
                self.tree.setCurrentItem(it)
                return


class FolderPicker(QDialog):
    """Tick the folders of a repo to download; sizes come from the server."""

    def __init__(self, repo: str, files: list[dict], current: list[str] | None, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Choose folders – {repo}")
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Folder", "Size"])
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        dirs = [f for f in files if "/" in f["path"]]
        top_files = [f for f in files if "/" not in f["path"] and f["path"] not in (".gitattributes", "README.md")]
        self.folders = _build(self.tree, dirs, lambda *_: None)
        for path, it in self.folders.items():
            it.setText(1, _size(int(it.data(0, TOTAL) or 0)))
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable | Qt.ItemIsAutoTristate)
            it.setCheckState(0, Qt.Unchecked)
        self.top = None
        if top_files:
            self.top = QTreeWidgetItem(self.tree, ["Files at the top of the repo",
                                                   _size(sum(int(f["size"] or 0) for f in top_files))])
            self.top.setFlags(self.top.flags() | Qt.ItemIsUserCheckable)
            self.top.setCheckState(0, Qt.Unchecked)
            self.top.setToolTip(0, "\n".join(f["path"] for f in top_files[:20]))
        for c in current or []:
            if c == TOP_FILES and self.top:
                self.top.setCheckState(0, Qt.Checked)
            elif c in self.folders:
                self.folders[c].setCheckState(0, Qt.Checked)
        for path, it in self.folders.items():
            it.setExpanded("/" not in path and len([p for p in self.folders if "/" not in p]) <= 3)
        self.total = QLabel()
        self.tree.itemChanged.connect(lambda *_: self._sum())
        everything = QPushButton("Everything")
        everything.clicked.connect(lambda: self._set_all(Qt.Checked))
        nothing = QPushButton("Clear")
        nothing.clicked.connect(lambda: self._set_all(Qt.Unchecked))
        self.bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.bb.button(QDialogButtonBox.Ok).setText("Download")
        self.bb.accepted.connect(self.accept)
        self.bb.rejected.connect(self.reject)
        row = QHBoxLayout()
        row.addWidget(everything)
        row.addWidget(nothing)
        row.addStretch(1)
        row.addWidget(self.total)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Only the folders you tick come down to this computer. The rest stays on the server "
                             "until you need it; opening a file fetches its folder and anything it links to."))
        lay.addWidget(self.tree)
        lay.addLayout(row)
        lay.addWidget(self.bb)
        self.resize(620, 560)
        self._sum()

    def _set_all(self, state):
        for path, it in self.folders.items():
            if "/" not in path:
                it.setCheckState(0, state)
        if self.top:
            self.top.setCheckState(0, state)

    def chosen(self) -> list[str] | None:
        """Smallest set of folders covering what's ticked; None = everything."""
        out = []

        def walk(it: QTreeWidgetItem):
            for i in range(it.childCount()):
                c = it.child(i)
                if c is self.top:
                    continue
                if c.checkState(0) == Qt.Checked:
                    out.append(c.data(0, FOLDER))
                elif c.checkState(0) == Qt.PartiallyChecked:
                    walk(c)
        walk(self.tree.invisibleRootItem())
        top = bool(self.top and self.top.checkState(0) == Qt.Checked)
        all_top = all(it.checkState(0) == Qt.Checked for p, it in self.folders.items() if "/" not in p)
        if all_top and (top or self.top is None):
            return None
        return out + ([TOP_FILES] if top else [])

    def _sum(self):
        n = 0
        ch = self.chosen()
        if ch is None:
            n = sum(int(it.data(0, TOTAL) or 0) for p, it in self.folders.items() if "/" not in p)
            ch = []
            if self.top:
                n += _parse(self.top.text(1))
        for c in ch:
            n += _parse(self.top.text(1)) if c == TOP_FILES else int(self.folders[c].data(0, TOTAL) or 0)
        self.total.setText(f"To download: {_size(n)}")
        self.bb.button(QDialogButtonBox.Ok).setEnabled(self.chosen() is None or bool(self.chosen()))


def _parse(text: str) -> int:
    num, unit = text.split()
    return int(float(num) * {"B": 1, "KB": 1024, "MB": 1024 ** 2, "GB": 1024 ** 3}[unit])
