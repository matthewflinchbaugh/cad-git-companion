"""Approvals: change requests waiting for an approver, and the person's own, with before/after previews."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QMainWindow,
                               QPushButton, QSplitter, QTableWidget, QTableWidgetItem, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout, QWidget)

from ..config import APP_NAME
from .preview_pane import PreviewPane

STATUS_COLOUR = {"waiting for approval": "#e65100", "approved": "#2e7d32", "sent back": "#c62828"}


class ApprovalsWindow(QMainWindow):
    # (action, change dict, extra) handled by the controller: refresh, select, file, approve, send_back, withdraw, web
    act = Signal(str, object, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Approvals – {APP_NAME}")
        self.resize(1250, 760)
        self.current: dict | None = None

        self.list = QTreeWidget()
        self.list.setHeaderLabels(["Change", "By", "Status"])
        self.list.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.list.itemSelectionChanged.connect(self._selected)
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(lambda: self.act.emit("refresh", None, None))
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.addWidget(refresh)
        ll.addWidget(self.list)

        self.head = QLabel("Select a change.")
        self.head.setTextFormat(Qt.RichText)
        self.head.setWordWrap(True)
        self.head.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.files = QTableWidget(0, 2)
        self.files.setHorizontalHeaderLabels(["File", "Change"])
        self.files.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.files.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.files.setSelectionMode(QAbstractItemView.SingleSelection)
        self.files.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.files.setMaximumHeight(150)
        self.files.itemSelectionChanged.connect(self._file_selected)
        self.before = PreviewPane("Before (main now)")
        self.after = PreviewPane("After (this change)")
        pv = QSplitter()
        pv.addWidget(self.before)
        pv.addWidget(self.after)

        self.b_approve = QPushButton("Approve && update main")
        self.b_approve.setStyleSheet("font-weight:bold")
        self.b_back = QPushButton("Send back…")
        self.b_withdraw = QPushButton("Withdraw my change")
        self.b_web = QPushButton("Open on web")
        self.b_approve.clicked.connect(lambda: self._ask("approve", "Approve and update main",
                                                         "Note for the history (optional):", False))
        self.b_back.clicked.connect(lambda: self._ask("send_back", "Send back",
                                                      "What needs changing? The author sees this:", True))
        self.b_withdraw.clicked.connect(lambda: self.act.emit("withdraw", self.current, None))
        self.b_web.clicked.connect(lambda: self.act.emit("web", self.current, None))
        buttons = QHBoxLayout()
        for b in (self.b_approve, self.b_back, self.b_withdraw):
            buttons.addWidget(b)
        buttons.addStretch(1)
        buttons.addWidget(self.b_web)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.addWidget(self.head)
        rl.addWidget(self.files)
        rl.addWidget(pv, 1)
        rl.addLayout(buttons)

        split = QSplitter()
        split.addWidget(left)
        split.addWidget(right)
        split.setSizes([380, 870])
        self.setCentralWidget(split)
        self._buttons()

    # --- filling ------------------------------------------------------------------------------
    def set_changes(self, changes: list[dict]):
        keep = (self.current or {}).get("repo"), (self.current or {}).get("number")
        self.list.clear()
        groups = {
            "wait": QTreeWidgetItem(["Waiting for you to approve", "", ""]),
            "mine": QTreeWidgetItem(["My changes", "", ""]),
            "other": QTreeWidgetItem(["Other open changes", "", ""]),
        }
        for g in groups.values():
            f = g.font(0)
            f.setBold(True)
            g.setFont(0, f)
            g.setFlags(Qt.ItemIsEnabled)
            self.list.addTopLevelItem(g)
        select = None
        for c in changes:
            key = ("wait" if c["can_approve"] and c["status"] != "sent back" else "mine" if c["mine"] else "other")
            it = QTreeWidgetItem([f"{c['repo']}  ·  {c['title']}", c["author"], c["status"]])
            it.setToolTip(0, f"{c['repo']} #{c['number']}\n{c['body']}")
            it.setForeground(2, QBrush(QColor(STATUS_COLOUR.get(c["status"], "#333"))))
            it.setData(0, Qt.UserRole, c)
            groups[key].addChild(it)
            if (c["repo"], c["number"]) == keep:
                select = it
        for key, g in groups.items():
            g.setText(0, g.text(0) + f"  ({g.childCount()})")
            g.setExpanded(True)
            g.setHidden(g.childCount() == 0 and key == "other")
        if not select:   # start on the first change waiting for me, else my own
            for key in ("wait", "mine", "other"):
                if groups[key].childCount():
                    select = groups[key].child(0)
                    break
        if select:
            self.list.setCurrentItem(select)
        elif not changes:
            self.current = None
            self.head.setText("Nothing is waiting. Changes saved to protected projects appear here until an approver "
                              "approves them.")
            self.files.setRowCount(0)
            self._buttons()

    def set_files(self, c: dict, files: list[dict]):
        if c is not self.current:
            return
        self.files.setRowCount(0)
        for f in files:
            r = self.files.rowCount()
            self.files.insertRow(r)
            name = QTableWidgetItem(f["path"])
            name.setData(Qt.UserRole, f)
            self.files.setItem(r, 0, name)
            self.files.setItem(r, 1, QTableWidgetItem(f["status"]))
        if files:
            self.files.selectRow(0)

    # --- selection ----------------------------------------------------------------------------
    def _selected(self):
        items = self.list.selectedItems()
        c = items[0].data(0, Qt.UserRole) if items else None
        if not c:
            return
        self.current = c
        notes = f"<br><span style='color:#c62828'><b>Sent back:</b> {c['notes']}</span>" if c.get("notes") else ""
        body = c["body"].replace("\n", "<br>")
        self.head.setText(f"<b>{c['title']}</b> &nbsp; <span style='color:{STATUS_COLOUR.get(c['status'], '#333')}'>"
                          f"{c['status']}</span><br><small>{c['repo']} #{c['number']} · by {c['author']} · "
                          f"updated {c['updated']}</small><br>{body}{notes}"
                          + ("".join(f"<br><span style='color:#c62828'><b>⚠ </b>{p}</span>" for p in c.get("problems", []))))
        self.files.setRowCount(0)
        self.before.message("Loading…")
        self.after.message("Loading…")
        self._buttons()
        self.act.emit("select", c, None)

    def _file_selected(self):
        rows = {i.row() for i in self.files.selectedIndexes()}
        if not rows or not self.current:
            return
        f = self.files.item(min(rows), 0).data(Qt.UserRole)
        self.before.busy(f["old"])
        self.after.busy(f["path"])
        self.act.emit("file", self.current, f)

    def _buttons(self):
        c = self.current
        blocked = bool(c and c.get("problems"))
        self.b_approve.setEnabled(bool(c and c["can_approve"]) and not blocked)
        self.b_approve.setText("Approve my own change && update main" if c and c.get("self_approve")
                               else "Approve && update main")
        self.b_back.setEnabled(bool(c and c["can_approve"] and not c.get("self_approve")))
        self.b_withdraw.setEnabled(bool(c and c["mine"]))
        self.b_web.setEnabled(bool(c))
        self.b_approve.setToolTip("\n".join(c["problems"]) if blocked else "" if not c or c["can_approve"] else
                                  "Only people allowed to approve in this project can approve changes.")

    def _ask(self, action: str, title: str, label: str, required: bool):
        if not self.current:
            return
        text, ok = QInputDialog.getMultiLineText(self, title, f"{self.current['repo']} – {self.current['title']}\n\n{label}")
        if not ok or (required and not text.strip()):
            return
        self.act.emit(action, self.current, text.strip())
