"""Main window: a sidebar of groups, a grid of project cards, and a details panel."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QModelIndex, QRect, QSize, Qt, Signal
from PySide6.QtGui import (QAction, QBrush, QColor, QFont, QPainter, QPainterPath, QPixmap, QStandardItem,
                           QStandardItemModel)
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QFrame, QHBoxLayout, QHeaderView, QLabel,
                               QLineEdit, QListView, QListWidget, QListWidgetItem, QMainWindow, QMenu, QPushButton,
                               QSplitter, QStyle, QStyledItemDelegate, QTableWidget, QTableWidgetItem, QTabWidget,
                               QToolButton, QVBoxLayout, QWidget)

from ..config import APP_NAME, CAD_SUFFIXES
from ..library import RepoEntry
from .file_tree import FileTree
from .preview_pane import PreviewPane
from .theme import ACCENT, chip_colors, is_dark

ENTRY = Qt.UserRole + 1
THUMB = Qt.UserRole + 2
CARD_W, CARD_H, THUMB_H = 210, 204, 128


def _size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


def _font(base: QFont, px: int, bold: bool = False) -> QFont:
    f = QFont(base)
    f.setPixelSize(px)
    f.setBold(bold)
    return f


def _status(e: RepoEntry) -> str:
    if e.new:
        return "not on server"
    return e.status.label if e.status else ("not downloaded" if not e.cloned else "")


class CardDelegate(QStyledItemDelegate):
    """Draws one project as a rounded card: picture, name, owner and a status chip."""

    def __init__(self, win: "MainWindow"):
        super().__init__(win)
        self.win = win

    def sizeHint(self, *_):
        return QSize(CARD_W + 12, CARD_H + 12)

    def paint(self, p: QPainter, opt, idx: QModelIndex):
        e: RepoEntry = idx.data(ENTRY)
        if e is None:
            return
        dark = is_dark()
        r = opt.rect.adjusted(6, 6, -6, -6)
        sel = bool(opt.state & QStyle.State_Selected)
        hover = bool(opt.state & QStyle.State_MouseOver)
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(r, 12, 12)
        p.fillPath(path, QColor("#24272c" if dark else "#ffffff"))
        p.setPen(QColor(ACCENT) if sel else QColor("#3a3f46" if dark else ("#c9ced6" if hover else "#e1e4e8")))
        if sel:
            pen = p.pen()
            pen.setWidthF(2)
            p.setPen(pen)
        p.drawPath(path)

        # picture area
        tr = QRect(r.left() + 1, r.top() + 1, r.width() - 2, THUMB_H)
        clip = QPainterPath()
        clip.addRoundedRect(tr, 11, 11)
        p.save()
        p.setClipPath(clip)
        p.fillRect(tr.adjusted(0, 0, 0, 12), QColor("#e9edf2"))
        png = idx.data(THUMB) if self.win.show_thumbs.isChecked() else None
        if png:
            pm = QPixmap(png)
            if not pm.isNull():
                pm = pm.scaled(tr.size() - QSize(16, 12), Qt.KeepAspectRatio, Qt.SmoothTransformation)
                p.drawPixmap(tr.left() + (tr.width() - pm.width()) // 2, tr.top() + (tr.height() - pm.height()) // 2, pm)
        else:
            p.setFont(_font(opt.font, 34))
            p.setPen(QColor("#a4adba"))
            p.drawText(tr, Qt.AlignCenter, "⬡")
        p.restore()

        # fork badge on the picture
        if e.repo.fork:
            mine = e.repo.owner == self.win.my_login
            self._chip(p, opt, tr.left() + 8, tr.top() + 8, "my fork" if mine else f"fork · {e.repo.owner}",
                       QColor(ACCENT) if mine else QColor("#5b6470"), QColor("#ffffff"))

        # name and owner
        p.setFont(_font(opt.font, 14, True))
        p.setPen(QColor("#eef0f3" if dark else "#1d2127"))
        name_r = QRect(r.left() + 12, tr.bottom() + 8, r.width() - 24, 20)
        p.drawText(name_r, Qt.AlignLeft | Qt.AlignVCenter, p.fontMetrics().elidedText(e.repo.name, Qt.ElideRight, name_r.width()))
        p.setFont(_font(opt.font, 12))
        p.setPen(QColor("#9aa3ae" if dark else "#6b7480"))
        own_r = QRect(r.left() + 12, name_r.bottom() + 2, r.width() - 24, 16)
        p.drawText(own_r, Qt.AlignLeft | Qt.AlignVCenter, e.repo.owner)

        st = _status(e)
        if st:
            bg, fg = chip_colors(st)
            self._chip(p, opt, r.left() + 12, own_r.bottom() + 6, st, bg, fg, small=True)
        p.restore()

    @staticmethod
    def _chip(p: QPainter, opt, x: int, y: int, text: str, bg: QColor, fg: QColor, small: bool = False):
        p.setFont(_font(opt.font, 11 if small else 12, True))
        w = p.fontMetrics().horizontalAdvance(text) + 14
        h = p.fontMetrics().height() + 4
        cr = QRect(x, y, w, h)
        cp = QPainterPath()
        cp.addRoundedRect(cr, h / 2, h / 2)
        p.fillPath(cp, bg)
        p.setPen(fg)
        p.drawText(cr, Qt.AlignCenter, text)


class MainWindow(QMainWindow):
    # actions the controller handles
    act = Signal(str, object)   # (action name, payload)

    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(1500, 880)
        self.current: RepoEntry | None = None   # the copy being shown (original or a fork)
        self.my_login = ""
        self.roots: list[RepoEntry] = []
        self.thumbs: dict[str, str] = {}
        self.view_key = ("all", "")
        self._approvals = 0
        self.features: frozenset = frozenset({"forks", "pulls", "approvals", "create", "browse_remote"})

        # --- sidebar -----------------------------------------------------------------------
        side = QFrame(objectName="sidebar")
        sl = QVBoxLayout(side)
        sl.setContentsMargins(12, 16, 12, 12)
        brand = QLabel("CAD Library", objectName="brand")
        sub = QLabel("CAD Git Companion", objectName="brandSub")
        self.nav = QListWidget(objectName="nav")
        self.nav.setFocusPolicy(Qt.NoFocus)
        self.nav.itemClicked.connect(self._nav_clicked)
        self.btn_settings = QPushButton("Settings", objectName="flat")
        self.btn_settings.clicked.connect(lambda: self.act.emit("settings", None))
        self.btn_signin = QPushButton("Sign in…", objectName="flat")
        self.btn_signin.clicked.connect(lambda: self.act.emit("sign_in", None))
        self.who = QLabel("Not signed in", objectName="muted")
        self.who.setWordWrap(True)
        self.sc_state = QLabel("", objectName="muted")
        sl.addWidget(brand)
        sl.addWidget(sub)
        sl.addSpacing(14)
        sl.addWidget(self.nav, 1)
        sl.addWidget(self.sc_state)
        sl.addWidget(self.who)
        sl.addWidget(self.btn_settings)
        sl.addWidget(self.btn_signin)

        # --- grid --------------------------------------------------------------------------
        center = QWidget(objectName="center")
        cl = QVBoxLayout(center)
        cl.setContentsMargins(18, 16, 18, 8)
        top = QHBoxLayout()
        self.heading = QLabel("All projects", objectName="heading")
        self.filter = QLineEdit(objectName="search")
        self.filter.setPlaceholderText("Search projects…")
        self.filter.setClearButtonEnabled(True)
        self.filter.textChanged.connect(lambda _: self._fill_grid())
        self.filter.setMaximumWidth(320)
        refresh = QPushButton("Refresh", objectName="ghost")
        refresh.clicked.connect(lambda: self.act.emit("refresh", self._payload()))
        new = self.b_new = QPushButton("+  New project", objectName="primary")
        new.clicked.connect(lambda: self.act.emit("new_repo", self._payload()))
        top.addWidget(self.heading)
        top.addStretch(1)
        top.addWidget(self.filter)
        top.addWidget(refresh)
        top.addWidget(new)
        opts = QHBoxLayout()
        self.show_forks = QCheckBox("Show forks in the grid")
        self.show_forks.setChecked(False)
        self.show_forks.toggled.connect(lambda _: self._fill_grid())
        self.show_thumbs = QCheckBox("Thumbnails")
        self.show_thumbs.setChecked(True)
        self.show_thumbs.toggled.connect(lambda on: (self.grid.viewport().update(), self.act.emit("thumbs", {"on": on})))
        self.count = QLabel("", objectName="muted")
        opts.addWidget(self.count)
        opts.addStretch(1)
        opts.addWidget(self.show_forks)
        opts.addWidget(self.show_thumbs)

        self.model = QStandardItemModel(self)
        self.grid = QListView(objectName="grid")
        self.grid.setModel(self.model)
        self.grid.setViewMode(QListView.IconMode)
        self.grid.setResizeMode(QListView.Adjust)
        self.grid.setMovement(QListView.Static)
        self.grid.setUniformItemSizes(True)
        self.grid.setSpacing(4)
        self.grid.setMouseTracking(True)
        self.grid.setSelectionMode(QAbstractItemView.SingleSelection)
        self.grid.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.grid.setItemDelegate(CardDelegate(self))
        self.grid.selectionModel().currentChanged.connect(self._card_selected)
        self.grid.doubleClicked.connect(lambda _: self.act.emit("pull", self._payload())
                                        if self.current and not self.current.cloned else None)
        self.grid.setContextMenuPolicy(Qt.CustomContextMenu)
        self.grid.customContextMenuRequested.connect(lambda pos: self._more_menu().exec(self.grid.viewport().mapToGlobal(pos)))
        self.empty = QLabel("", objectName="empty")
        self.empty.setAlignment(Qt.AlignCenter)
        cl.addLayout(top)
        cl.addLayout(opts)
        cl.addWidget(self.grid, 1)
        cl.addWidget(self.empty)
        self.empty.hide()

        # --- details -----------------------------------------------------------------------
        det = QFrame(objectName="details")
        dl = QVBoxLayout(det)
        dl.setContentsMargins(16, 16, 16, 12)
        self.d_title = QLabel("Select a project", objectName="dTitle")
        self.d_title.setWordWrap(True)
        self.d_sub = QLabel("", objectName="muted")
        self.d_sub.setWordWrap(True)
        self.d_sub.setTextFormat(Qt.RichText)
        self.copies = QComboBox()
        self.copies.setToolTip("The original project, your fork and other people's forks")
        self.copies.activated.connect(self._copy_chosen)
        self.copies_label = QLabel("Version", objectName="fieldLabel")

        btns = QHBoxLayout()
        self.b_get = QPushButton("Download", objectName="primary")
        self.b_get.clicked.connect(lambda: self.act.emit("pull", self._payload()))
        self.b_commit = QPushButton("Save changes…", objectName="ghost")
        self.b_commit.setToolTip("Commit and push your changes with a note on what changed")
        self.b_commit.clicked.connect(lambda: self.act.emit("commit", self._payload()))
        self.b_open = QPushButton("Open in SolidCraft", objectName="ghost")
        self.b_open.clicked.connect(lambda: self.act.emit("open", self._payload()))
        from .. import fusion
        self.b_fusion = QPushButton("Open in Fusion 360", objectName="ghost")
        self.b_fusion.clicked.connect(lambda: self.act.emit("open_fusion", self._payload()))
        self.b_fusion.setVisible(fusion.installed())
        self.b_more = QToolButton(objectName="more")
        self.b_more.setText("•••")
        self.b_more.setPopupMode(QToolButton.InstantPopup)
        self.b_more.setMenu(self._more_menu())
        for b in (self.b_get, self.b_commit, self.b_open, self.b_fusion):
            btns.addWidget(b)
        btns.addWidget(self.b_more)
        btns.addStretch(1)

        self.preview = PreviewPane("Preview")
        self.preview.setMinimumHeight(240)
        self.files = FileTree()
        self.files.activated.connect(lambda: self.act.emit("open", self._payload()))
        self.files.selected.connect(lambda: self.act.emit("file_selected", self._payload()))
        self.files.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.files.tree.customContextMenuRequested.connect(self._files_menu)
        self.hist = QTableWidget(0, 4)
        self.hist.setHorizontalHeaderLabels(["Date", "Who", "What changed", "Commit"])
        self.hist.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.hist.verticalHeader().hide()
        self.hist.setShowGrid(False)
        self.hist.setAlternatingRowColors(True)
        self.hist.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tabs = QTabWidget()
        self.tabs.addTab(self.files, "Files")
        self.tabs.addTab(self.hist, "History")
        lower = QSplitter(Qt.Vertical)
        lower.addWidget(self.preview)
        lower.addWidget(self.tabs)
        lower.setSizes([360, 300])
        lower.setChildrenCollapsible(False)

        dl.addWidget(self.d_title)
        dl.addWidget(self.d_sub)
        dl.addSpacing(6)
        dl.addWidget(self.copies_label)
        dl.addWidget(self.copies)
        dl.addSpacing(6)
        dl.addLayout(btns)
        dl.addSpacing(6)
        dl.addWidget(lower, 1)

        split = QSplitter()
        split.addWidget(side)
        split.addWidget(center)
        split.addWidget(det)
        split.setSizes([220, 760, 520])
        split.setStretchFactor(1, 1)
        split.setChildrenCollapsible(False)
        self.setCentralWidget(split)
        self.statusBar().setSizeGripEnabled(False)
        self._update_buttons()

    # --- menus --------------------------------------------------------------------------------
    def _more_menu(self) -> QMenu:
        m = QMenu(self)

        def a(text, name, enabled=True):
            x = QAction(text, m)
            x.setEnabled(enabled)
            x.triggered.connect(lambda: self.act.emit(name, self._payload()))
            m.addAction(x)

        e = self.current
        has, cloned, fork = e is not None, bool(e and e.cloned), bool(e and e.repo.fork)
        if "forks" in self.features:
            a("Fork…", "fork", has)
            a("Update from original", "update_fork", fork)
            a("Offer changes to original…", "pull_request", fork)
            m.addSeparator()
        a("Choose folders to download…", "choose_folders", has)
        a("Download linked files of selected", "fetch_linked", cloned)
        m.addSeparator()
        a("Lock selected file", "lock", has)
        a("Unlock selected file", "unlock", has)
        m.addSeparator()
        a("Show folder", "show_folder", cloned or bool(e and e.new))
        a("Open on web", "web", has)
        m.addSeparator()
        a("Remove from this computer…", "remove_local", cloned)
        m.aboutToShow.connect(lambda: None)
        return m

    def _refresh_more(self):
        self.b_more.setMenu(self._more_menu())

    # --- what's selected ----------------------------------------------------------------------
    def _payload(self) -> dict:
        return {"entry": self.current, "files": self.files.selected_files(), "folders": self.files.selected_folders()}

    def _files_menu(self, pos):
        it = self.files.tree.itemAt(pos)
        if it is None or self.current is None:
            return
        if not it.isSelected():
            self.files.tree.setCurrentItem(it)
        m = QMenu(self)

        def a(text, name):
            x = QAction(text, m)
            x.triggered.connect(lambda: self.act.emit(name, self._payload()))
            m.addAction(x)
        files, folders = self.files.selected_files(), self.files.selected_folders()
        if files:
            a("Open in SolidCraft", "open")
            a("Open in Fusion 360", "open_fusion")
            if any(f["local"] for f in files):
                a("Download linked files", "fetch_linked")
            m.addSeparator()
            a("Lock", "lock")
            a("Unlock", "unlock")
            a("Break someone else's lock (approvers)", "break_lock")
        if folders:
            if files:
                m.addSeparator()
            a("Download this folder" if len(folders) == 1 else "Download these folders", "add_folders")
            if self.current.cloned:
                a("Remove from this computer", "drop_folders")
        m.exec(self.files.tree.viewport().mapToGlobal(pos))

    def _card_selected(self, idx: QModelIndex, _prev=None):
        e = idx.data(ENTRY) if idx.isValid() else None
        self._show_entry(e)

    def _show_entry(self, e: RepoEntry | None):
        self.current = e
        self._fill_copies()
        self._update_buttons()
        self._fill_header()
        self.files.clear()
        self.hist.setRowCount(0)
        self.preview.message("Select a file to preview it.")
        self.act.emit("repo_selected", e)

    def _root_of(self, e: RepoEntry) -> RepoEntry:
        for r in self.roots:
            if r is e or e in r.forks:
                return r
        return e

    def _fill_copies(self):
        self.copies.blockSignals(True)
        self.copies.clear()
        e = self.current
        if e is None:
            self.copies.setEnabled(False)
            self.copies.blockSignals(False)
            return
        root = self._root_of(e)
        mine = [f for f in root.forks if f.repo.owner == self.my_login]
        others = sorted((f for f in root.forks if f.repo.owner != self.my_login), key=lambda f: f.repo.owner.lower())
        options = [(root, f"Original · {root.repo.full_name}")]
        options += [(f, f"My fork · {f.repo.full_name}") for f in mine]
        options += [(f, f"{f.repo.owner}'s fork") for f in others]
        for ent, label in options:
            st = _status(ent)
            self.copies.addItem(f"{label}   —   {st}" if st else label, ent)
            if ent is e:
                self.copies.setCurrentIndex(self.copies.count() - 1)
        self.copies.setEnabled(len(options) > 1)
        self.copies_label.setText(f"Version  ·  {len(options) - 1} fork(s)" if len(options) > 1 else "Version")
        self.copies.blockSignals(False)

    def _copy_chosen(self, i: int):
        e = self.copies.itemData(i)
        if e is not None and e is not self.current:
            self.current = e
            self._update_buttons()
            self._fill_header()
            self.files.clear()
            self.hist.setRowCount(0)
            self.act.emit("repo_selected", e)

    def _fill_header(self):
        e = self.current
        if e is None:
            self.d_title.setText("Select a project")
            self.d_sub.setText("")
            return
        self.d_title.setText(e.repo.name)
        kind = f"fork of {e.repo.parent}" if e.repo.fork and e.repo.parent else e.repo.owner
        where = (f"<br><span>Only on this computer: {e.local}. Add it to share it.</span>" if e.new
                 else f"<br><span>On this computer: {e.local}</span>" if e.cloned
                 else "<br><span>Not on this computer yet. Download to work on it.</span>")
        desc = f"<br>{e.repo.description}" if e.repo.description else ""
        self.d_sub.setText(f"{kind}{desc}{where}")

    def _update_buttons(self):
        e = self.current
        has = e is not None
        for b in (self.b_get, self.b_commit, self.b_open, self.b_fusion, self.b_more):
            b.setEnabled(has)
        if has:
            self.b_get.setText("Add as project…" if e.new else "Pull latest" if e.cloned else "Download")
            self.b_commit.setEnabled(e.cloned)
        self._refresh_more()

    # --- sidebar ------------------------------------------------------------------------------
    def _build_nav(self):
        keep = self.view_key
        self.nav.clear()

        def add(text, key, header=False):
            it = QListWidgetItem(text)
            if header:
                it.setFlags(Qt.NoItemFlags)
                it.setFont(_font(it.font(), 11, True))
                it.setForeground(QBrush(QColor("#8a93a0")))
            else:
                it.setData(Qt.UserRole, key)
            self.nav.addItem(it)
            if key == keep:
                self.nav.setCurrentItem(it)
            return it

        mine = sum(1 for r in self.roots for f in r.forks if f.repo.owner == self.my_login)
        add("LIBRARY", None, True)
        add("All projects", ("all", ""))
        add("On this computer", ("local", ""))
        add(f"My forks  ({mine})" if mine else "My forks", ("myforks", ""))
        add("GROUPS", None, True)
        owners = sorted({r.repo.owner for r in self.roots}, key=lambda o: (o == self.my_login, o.lower()))
        for o in owners:
            add("My projects" if o == self.my_login else o, ("owner", o))
        if "pulls" not in self.features:
            self.nav_approvals = None
            if self.nav.currentItem() is None:
                self.nav.setCurrentRow(1)
            return
        add("REVIEW", None, True)
        self.nav_approvals = add(f"Approvals  ({self._approvals})" if self._approvals else "Approvals", ("approvals", ""))
        if self.nav.currentItem() is None:
            self.nav.setCurrentRow(1)

    def _nav_clicked(self, it: QListWidgetItem):
        key = it.data(Qt.UserRole)
        if not key:
            return
        if key[0] == "approvals":
            self.act.emit("approvals", None)
            self._build_nav()   # keep the previous view selected
            return
        self.view_key = tuple(key)
        self._fill_grid()

    def set_features(self, features) -> None:
        """Hide what this git platform can't do (forks, pull requests, creating projects)."""
        self.features = frozenset(features)
        self.b_new.setVisible("create" in self.features)
        self.show_forks.setVisible("forks" in self.features)
        self._refresh_more()

    # --- filling ------------------------------------------------------------------------------
    def set_repos(self, roots: list[RepoEntry], my_login: str, keep: str | None = None):
        self.my_login = my_login
        self.roots = roots
        self._build_nav()
        self._fill_grid(keep or (self.current.repo.full_name if self.current else None))

    def _visible(self) -> list[RepoEntry]:
        kind, val = self.view_key
        t = self.filter.text().lower().strip()
        out: list[RepoEntry] = []
        for r in self.roots:
            forks = [f for f in r.forks]
            if kind == "myforks":
                cands = [f for f in forks if f.repo.owner == self.my_login]
            else:
                cands = [r] + (forks if self.show_forks.isChecked() else [])
                if kind == "owner":
                    cands = [c for c in cands if c.repo.owner == val or (c is not r and r.repo.owner == val)]
                elif kind == "local":
                    cands = [c for c in [r] + forks if c.cloned or c.new]
            for c in cands:
                if not t or t in c.repo.full_name.lower() or t in (c.repo.description or "").lower():
                    out.append(c)
        return out

    def _fill_grid(self, keep: str | None = None):
        keep = keep or (self.current.repo.full_name if self.current else None)
        kind, val = self.view_key
        self.heading.setText({"all": "All projects", "local": "On this computer", "myforks": "My forks"}.get(
            kind, "My projects" if val == self.my_login else val))
        entries = self._visible()
        self.grid.selectionModel().blockSignals(True)
        self.model.clear()
        select = None
        for e in entries:
            it = QStandardItem()
            it.setData(e, ENTRY)
            it.setData(self.thumbs.get(e.repo.full_name), THUMB)
            it.setToolTip(f"{e.repo.full_name}\n{e.repo.description or ''}".strip())
            it.setEditable(False)
            self.model.appendRow(it)
            if keep and e.repo.full_name == keep:
                select = it
        self.grid.selectionModel().blockSignals(False)
        n = len(entries)
        self.count.setText(f"{n} project{'s' if n != 1 else ''}")
        self.empty.setVisible(n == 0)
        self.grid.setVisible(n > 0)
        self.empty.setText("Nothing here yet." if not self.filter.text() else "No projects match your search.")
        if select is not None:
            self.grid.setCurrentIndex(select.index())
        elif keep:
            # the kept copy is a fork that isn't a card: select its original and pick the fork in Version
            for r in self.roots:
                for f in r.forks:
                    if f.repo.full_name == keep:
                        for row in range(self.model.rowCount()):
                            if self.model.item(row).data(ENTRY) is r:
                                self.grid.selectionModel().blockSignals(True)
                                self.grid.setCurrentIndex(self.model.index(row, 0))
                                self.grid.selectionModel().blockSignals(False)
                        self._show_entry(f)
                        return

    # --- thumbnails ---------------------------------------------------------------------------
    def set_thumbnail(self, full: str, png: str):
        self.thumbs[full] = png
        for row in range(self.model.rowCount()):
            it = self.model.item(row)
            if it.data(ENTRY).repo.full_name == full:
                it.setData(png, THUMB)

    # --- details ------------------------------------------------------------------------------
    def set_files(self, e: RepoEntry, files: list[dict], locks: list[dict]):
        if e is not self.current:
            return
        self._fill_header()
        self._update_buttons()
        keep = [f["path"] for f in self.files.selected_files()]
        self.files.fill(files, locks, self.my_login, e.cloned or e.new)
        if not keep:
            self.files.select_first((".sc", ".step", ".stp"))   # show the main design straight away

    def set_history(self, rows: list[dict]):
        self.hist.setRowCount(0)
        for h in rows:
            r = self.hist.rowCount()
            self.hist.insertRow(r)
            for c, k in enumerate(("date", "author", "message", "hash")):
                self.hist.setItem(r, c, QTableWidgetItem(h[k]))

    def set_approvals_count(self, n: int):
        self._approvals = n
        if getattr(self, "nav_approvals", None) is not None:
            self.nav_approvals.setText(f"Approvals  ({n})" if n else "Approvals")

    def set_connection(self, server_text: str, solidcraft: bool):
        self.who.setText(server_text)
        self.sc_state.setText("● SolidCraft connected" if solidcraft else "○ SolidCraft not running")

    def closeEvent(self, ev):
        # closing the window keeps the app in the tray, so saves still ask for comments
        ev.ignore()
        self.hide()
