from __future__ import annotations

import webbrowser
from pathlib import Path

from PySide6.QtCore import Qt
import html

from PySide6.QtWidgets import (QSpinBox, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget)

from ..config import APP_NAME, Settings


TOKEN_PAGES = {
    "gitea": ("/user/settings/applications",
              "Under <b>Generate New Token</b>, give it a name, set <b>repository</b>, <b>organization</b> and "
              "<b>user</b> to <i>Read and Write</i>, then <b>Generate Token</b>."),
    "github": ("/settings/tokens?type=beta",
               "Create a <b>fine-grained token</b> for the repositories you'll use with <b>Contents</b>, "
               "<b>Pull requests</b> and <b>Administration</b> (for creating repos) set to <i>Read and write</i>. "
               "A classic token with the <b>repo</b> scope also works."),
    "gitlab": ("/-/user_settings/personal_access_tokens",
               "Add a token with the <b>api</b> and <b>write_repository</b> scopes."),
    "plain": ("", "Optional: a password or token for HTTPS remotes. Leave empty to use SSH keys or your git "
              "credential helper."),
}
DEFAULT_SERVERS = {"github": "https://github.com", "gitlab": "https://gitlab.com"}


class SignInDialog(QDialog):
    """Choose a git platform and sign in with a personal access token."""

    def __init__(self, settings: Settings, parent=None):
        super().__init__(parent)
        from ..forges import KINDS
        self.setWindowTitle(f"Account – {APP_NAME}")
        self.s = settings
        self.saved = QComboBox()
        self.saved.addItem("New account…", None)
        for a in settings.accounts:
            self.saved.addItem(f"{a.get('username')} @ {a.get('server') or KINDS.get(a.get('kind'), '')}", a)
        self.saved.currentIndexChanged.connect(self._pick_saved)
        self.kind = QComboBox()
        for k, label in KINDS.items():
            self.kind.addItem(label, k)
        self.server = QLineEdit(settings.server)
        self.user = QLineEdit(settings.username)
        self.token = QLineEdit()
        self.token.setEchoMode(QLineEdit.Password)
        self.open_btn = QPushButton("Open token page")
        self.open_btn.clicked.connect(self._open_token_page)
        self.open_btn.setMinimumHeight(34)
        self.help = QLabel()
        self.help.setWordWrap(True)
        self.repos = QPlainTextEdit()
        self.repos.setPlaceholderText("One repository address per line, e.g.\nhttps://git.example.com/cad/bracket.git\n"
                                      "git@git.example.com:cad/frame.git")
        self.repos.setPlainText("\n".join((settings.options or {}).get("repos", [])))
        self.approver_team = QLineEdit((settings.options or {}).get("approver_team", ""))
        self.approver_team.setPlaceholderText("optional, e.g. Approvers")
        self.approvals = QCheckBox("Send saves for approval when the main branch is protected")
        self.approvals.setChecked((settings.options or {}).get("approvals") != "off")
        self.form = QFormLayout()
        self.form.addRow("Saved accounts", self.saved)
        self.form.addRow("Platform", self.kind)
        self.form.addRow("Server", self.server)
        self.form.addRow("Username", self.user)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.token)
        row.addWidget(self.open_btn)
        w = QWidget()
        w.setLayout(row)
        self.form.addRow("Access token", w)
        self.form.addRow("Approver team", self.approver_team)
        self.form.addRow("Repositories", self.repos)
        self.form.addRow("", self.approvals)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Sign in")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(self.form)
        lay.addWidget(self.help)
        lay.addWidget(bb)
        self.kind.currentIndexChanged.connect(self._kind_changed)
        i = self.kind.findData(settings.kind or "gitea")
        self.kind.setCurrentIndex(max(i, 0))
        self._kind_changed()
        self.resize(600, 0)

    def _pick_saved(self, _i):
        a = self.saved.currentData()
        if not a:
            return
        self.kind.setCurrentIndex(max(self.kind.findData(a.get("kind")), 0))
        self.server.setText(a.get("server", ""))
        self.user.setText(a.get("username", ""))
        o = a.get("options") or {}
        self.repos.setPlainText("\n".join(o.get("repos", [])))
        self.approver_team.setText(o.get("approver_team", ""))
        self.approvals.setChecked(o.get("approvals") != "off")
        from ..config import Settings as S, get_token
        t = get_token(S(kind=a.get("kind"), server=a.get("server", ""), username=a.get("username", "")).account_key())
        self.token.setText(t or "")

    def _kind_changed(self, *_):
        k = self.kind.currentData()
        if k in DEFAULT_SERVERS and not self.server.text().strip():
            self.server.setText(DEFAULT_SERVERS[k])
        self.server.setPlaceholderText({"gitea": "https://git.example.com", "plain": "(not needed)"}.get(k, ""))
        plain = k == "plain"
        for wdg, show in ((self.repos, plain), (self.approver_team, k == "gitea"), (self.server, not plain),
                          (self.approvals, not plain)):
            wdg.setVisible(show)
            lab = self.form.labelForField(wdg)
            if lab:
                lab.setVisible(show)
        self.open_btn.setVisible(not plain)
        self.help.setText(TOKEN_PAGES[k][1] + ("" if plain else " Then paste it above."))

    def _open_token_page(self):
        k = self.kind.currentData()
        base = self.server.text().rstrip("/") or DEFAULT_SERVERS.get(k, "")
        if base and TOKEN_PAGES[k][0]:
            webbrowser.open(base + TOKEN_PAGES[k][0])

    def values(self) -> dict:
        k = self.kind.currentData()
        opts = {"approvals": "on" if self.approvals.isChecked() else "off"}
        if k == "plain":
            opts["repos"] = [l.strip() for l in self.repos.toPlainText().splitlines() if l.strip()]
            opts["username"] = self.user.text().strip()
        if k == "gitea" and self.approver_team.text().strip():
            opts["approver_team"] = self.approver_team.text().strip()
        return {"kind": k, "server": "" if k == "plain" else self.server.text().strip().rstrip("/"),
                "user": self.user.text().strip(), "token": self.token.text().strip(), "options": opts}


class CommitDialog(QDialog):
    """Asked on every save of a library file: what changed?"""

    def __init__(self, repo: str, files: list[str], can_export_step: bool, export_default: bool, parent=None):
        super().__init__(parent)
        self.setWindowTitle("What did you change?")
        self.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        lab = QLabel(f"<b>{repo}</b><br>" + "<br>".join(files[:8]) + ("<br>…" if len(files) > 8 else ""))
        lab.setTextFormat(Qt.RichText)
        self.message = QPlainTextEdit()
        self.message.setPlaceholderText("e.g. Widened the mounting slots to 6.5 mm")
        self.export_step = QCheckBox("Also save a STEP copy for other CAD programs")
        self.export_step.setChecked(export_default and can_export_step)
        self.export_step.setVisible(can_export_step)
        bb = QDialogButtonBox()
        self.commit_btn = bb.addButton("Commit && Push", QDialogButtonBox.AcceptRole)
        bb.addButton("Later", QDialogButtonBox.RejectRole)
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(lab)
        lay.addWidget(self.message)
        lay.addWidget(self.export_step)
        lay.addWidget(bb)
        self.resize(460, 260)
        self.message.setFocus()

    def _ok(self):
        if self.message.toPlainText().strip():
            self.accept()
        else:
            self.message.setPlaceholderText("Please describe the change – it becomes the history entry.")

    def text(self) -> str:
        return self.message.toPlainText().strip()


class NewRepoDialog(QDialog):
    def __init__(self, owners: list[str], default_owner: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("New CAD project")
        self.name = QLineEdit()
        self.name.setPlaceholderText("e.g. Dock Door Bracket")
        self.desc = QLineEdit()
        self.owner = QComboBox()
        self.owner.addItems(owners)
        if default_owner in owners:
            self.owner.setCurrentText(default_owner)
        form = QFormLayout(self)
        form.addRow("Name", self.name)
        form.addRow("Description", self.desc)
        form.addRow("Group / owner", self.owner)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        form.addRow(bb)
        self.resize(420, 0)


class AddFolderDialog(QDialog):
    """A folder someone made by hand: make it a project?"""

    def __init__(self, folder, owner: str, slug, parent=None):
        super().__init__(parent)
        from ..config import CAD_SUFFIXES, is_native
        self.setWindowTitle("Add as a new project?")
        files = [f for f in folder.rglob("*") if f.is_file() and not f.name.startswith(".")]
        native = [f for f in files if is_native(f.name)]
        cad = [f for f in files if f.suffix.lower() in CAD_SUFFIXES and f not in native]
        size = sum(f.stat().st_size for f in files if f not in native) / 1e6
        text = (f"The folder <b>{html.escape(folder.name)}</b> in <b>{html.escape(owner)}</b> isn't on the server yet.<br>"
                f"Add it as a new project and upload {len(files) - len(native)} file(s) ({size:.1f} MB)?")
        if native:
            text += (f"<br><br>{len(native)} SolidCraft/Fusion file(s) stay on this computer: STEP is the copy that's shared."
                     + ("" if cad else " <b>There is no STEP file in the folder yet.</b>"))
        top = QLabel(text)
        top.setWordWrap(True)
        self.name = QLineEdit(folder.name)
        self.desc = QLineEdit()
        self.note = QLabel()
        self.note.setWordWrap(True)
        form = QFormLayout(self)
        form.addRow(top)
        form.addRow("Name", self.name)
        form.addRow("Description", self.desc)
        form.addRow(self.note)
        bb = QDialogButtonBox()
        ok = bb.addButton("Add project", QDialogButtonBox.AcceptRole)
        bb.addButton("Not now", QDialogButtonBox.RejectRole)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        form.addRow(bb)

        def show(t):
            ok.setEnabled(bool(t.strip()))
            s = slug(t)
            self.note.setText("" if not t.strip() or s == folder.name else
                              f"The folder will be renamed to <b>{s}</b>. Close any file you have open from it first.")
            self.setFixedHeight(form.heightForWidth(460) + 8)   # room for the wrapped text
        self.name.textChanged.connect(show)
        self.setFixedWidth(460)
        show(self.name.text())


class PullRequestDialog(QDialog):
    def __init__(self, fork: str, parent_repo: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Offer changes to the original")
        self.title = QLineEdit()
        self.body = QPlainTextEdit()
        form = QFormLayout(self)
        form.addRow(QLabel(f"From <b>{fork}</b> to <b>{parent_repo}</b>"))
        form.addRow("Title", self.title)
        form.addRow("Details", self.body)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        form.addRow(bb)
        self.resize(480, 300)


class SettingsDialog(QDialog):
    def __init__(self, s: Settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.s = s
        self.library = QLineEdit(s.library)
        pick = QPushButton("…")
        pick.clicked.connect(self._pick)
        row = QHBoxLayout()
        row.addWidget(self.library)
        row.addWidget(pick)
        w = QWidget()
        w.setLayout(row)
        self.ask = QCheckBox("Ask what changed whenever a library file is saved")
        self.ask.setChecked(s.ask_on_save)
        self.step = QCheckBox("Tick 'also save a STEP copy' by default")
        self.step.setChecked(s.export_step_on_commit)
        self.pull = QCheckBox("Pull the latest before opening a file")
        self.pull.setChecked(s.auto_pull_on_open)
        self.lock = QCheckBox("Lock a file when opening it")
        self.lock.setChecked(s.lock_on_open)
        self.expiry = QSpinBox()
        self.expiry.setRange(0, 90)
        self.expiry.setSuffix(" days")
        self.expiry.setSpecialValueText("never")
        self.expiry.setValue(int(s.extra.get("lock_expiry_days", 7)))
        self.expiry.setToolTip("Approvers' apps release locks nobody has touched for this long.")
        form = QFormLayout(self)
        form.addRow("Library folder", w)
        for c in (self.ask, self.step, self.pull, self.lock):
            form.addRow(c)
        form.addRow("Release old locks after", self.expiry)
        self.autoupd = QCheckBox("Install new versions of this app automatically")
        self.autoupd.setChecked(bool(s.extra.get("auto_update", True)))
        form.addRow(self.autoupd)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        form.addRow(bb)

    def _pick(self):
        d = QFileDialog.getExistingDirectory(self, "Library folder", self.library.text())
        if d:
            self.library.setText(d)

    def apply(self) -> None:
        self.s.library = str(Path(self.library.text()).expanduser())
        self.s.ask_on_save = self.ask.isChecked()
        self.s.export_step_on_commit = self.step.isChecked()
        self.s.auto_pull_on_open = self.pull.isChecked()
        self.s.lock_on_open = self.lock.isChecked()
        self.s.extra["lock_expiry_days"] = self.expiry.value()
        self.s.extra["auto_update"] = self.autoupd.isChecked()
