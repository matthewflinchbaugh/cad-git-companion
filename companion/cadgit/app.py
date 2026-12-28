"""The companion app: tray icon, library window, save prompts, and the bridge to the SolidCraft plugin."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import traceback
import webbrowser
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QThreadPool, QTimer, Qt, Signal, Slot
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QInputDialog, QMenu, QMessageBox, QSystemTrayIcon

from . import __version__, fusion, updater
from .config import APP_NAME, CAD_SUFFIXES, MASTER_SUFFIXES, is_native, is_reference, Settings, clear_token, get_token, set_token
from . import forges
from .forges import ForgeError
from .gitops import check_tools
from .library import slug, Library, LibraryError, RepoEntry, SaveBlocked
from .solidcraft import Control, Listener, SolidCraftError
from .ui.file_tree import FolderPicker
from .ui.dialogs import AddFolderDialog, CommitDialog, NewRepoDialog, PullRequestDialog, SettingsDialog, SignInDialog
from .ui.main_window import MainWindow
from .ui.approvals import ApprovalsWindow
from . import preview

SC_NATIVE = {".sc", ".solidcraft"}


def app_icon() -> QIcon:
    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QColor("#2f7df6"))
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(4, 4, 56, 56, 12, 12)
    p.setPen(QColor("white"))
    f = QFont()
    f.setBold(True)
    f.setPixelSize(30)
    p.setFont(f)
    p.drawText(pm.rect(), Qt.AlignCenter, "G")
    p.end()
    return QIcon(pm)


# --- background jobs --------------------------------------------------------------------------
class _Sig(QObject):
    done = Signal(object, object)   # result, error text


class Job(QRunnable):
    """Runs fn on a pool thread; cb runs on the main thread. The signal object is owned by the
    controller (passed in) so it outlives the runnable while its queued result is delivered."""

    def __init__(self, fn, sig: "_Sig"):
        super().__init__()
        self.fn, self.sig = fn, sig

    def run(self):
        try:
            self.sig.done.emit(self.fn(), None)
        except Exception as e:   # shown to the person, so keep it readable
            self.sig.done.emit(None, str(e) or traceback.format_exc())


class Events(QObject):
    sc_event = Signal(str, dict)
    sc_state = Signal(bool)
    fs_change = Signal(str)
    folder_change = Signal()


class Controller(QObject):
    def __init__(self, app: QApplication):
        super().__init__()
        self.app = app
        self.settings = Settings.load()
        self.sc_docs: dict[str, tuple[str, str]] = {}   # SolidCraft document id -> (repo, library STEP it came from)
        self.pool = QThreadPool.globalInstance()
        self.pool.setMaxThreadCount(4)
        self.lib: Library | None = None
        self.connected = False
        self.sc_up = False
        self.control = Control()
        self.pending: dict[str, set[str]] = {}         # repo full name -> changed paths waiting for a comment
        self.pending_timers: dict[str, QTimer] = {}
        self.handled: dict[str, float] = {}            # path -> time a plugin request already committed it
        self.prompting = False
        self._told: set[str] = set()
        self._thumb_tried: set[str] = set()
        self._live: set = set()   # signal objects of running jobs
        self.preview_gen = 0      # drops previews of a file no longer selected
        self.approvals: ApprovalsWindow | None = None
        self.changes: list[dict] = []

        self.win = MainWindow()
        self.win.setWindowIcon(app_icon())
        self.win.show_thumbs.setChecked(self.settings.extra.get("show_thumbnails", True))
        self.win.act.connect(self.on_action)
        self.ev = Events()
        self.ev.sc_event.connect(self.on_sc_event, Qt.QueuedConnection)
        self.ev.sc_state.connect(self.on_sc_state, Qt.QueuedConnection)
        self.ev.fs_change.connect(self.on_fs_change, Qt.QueuedConnection)
        self.ev.folder_change.connect(self.look_for_folders, Qt.QueuedConnection)
        self._tray()
        self.listener = Listener(lambda n, p: self.ev.sc_event.emit(n, p), lambda up: self.ev.sc_state.emit(up))
        self.listener.start()
        self.observer = None
        self.bridge_timer = QTimer(self)
        self.bridge_timer.timeout.connect(self.poll_bridge)
        self.bridge_timer.start(1000)
        self.state_timer = QTimer(self)
        self.state_timer.timeout.connect(lambda: self.refresh(quiet=True))
        self.state_timer.start(120_000)

    # --- start ------------------------------------------------------------------------------
    def start(self):
        self.start_updates()
        try:
            what = fusion.ensure_addin(self.settings.library_path)
            if what and "CADLibrary.py" in what:
                self.notify("Fusion add-in installed", "Restart Fusion to get Save to CAD Library (File menu).")
        except Exception as err:
            self.notify("Fusion add-in not installed", str(err), error=True)
        self.offer_installs()
        problems = check_tools()
        if problems:
            QMessageBox.warning(self.win, APP_NAME, "\n\n".join(problems))
        token = get_token(self.settings.account_key()) if self.settings.username else None
        if not token:
            self.win.show()
            if not self.sign_in():
                return
        else:
            self.lib = Library(self.settings, token)
            self.win.show()
            self.refresh(first=True)

    def offer_installs(self):
        """First run (and any run where something is missing): offer to install what's needed."""
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        from PySide6.QtWidgets import QApplication
        from . import deps
        skipped = set(self.settings.extra.get("skip_installs", []))
        for m in deps.missing():
            if not m.required and m.name in skipped:
                continue
            how = ("I can install it for you now" + (" (you'll be asked for your password)." if m.admin else ".")
                   if m.commands else "It can't be installed automatically here, so I'll open its download page.")
            box = QMessageBox(self.win)
            box.setWindowTitle(f"{APP_NAME}: install {m.name}?")
            box.setIcon(QMessageBox.Question)
            box.setText(f"<b>{m.name}</b> isn't installed. It's {m.why}.")
            box.setInformativeText(how)
            go = box.addButton("Install" if m.commands else "Open download page", QMessageBox.AcceptRole)
            box.addButton("Not now", QMessageBox.RejectRole)
            never = None if m.required else box.addButton("Don't ask again", QMessageBox.DestructiveRole)
            box.exec()
            if box.clickedButton() is never:
                self.settings.extra["skip_installs"] = sorted(skipped | {m.name})
                self.settings.save()
                continue
            if box.clickedButton() is not go:
                continue
            if not m.commands:
                QDesktopServices.openUrl(QUrl(m.url))
                continue
            self.win.statusBar().showMessage(f"Installing {m.name}... this can take a few minutes.")
            QApplication.setOverrideCursor(Qt.WaitCursor)
            QApplication.processEvents()
            try:
                ok, out = deps.install(m)
            finally:
                QApplication.restoreOverrideCursor()
                self.win.statusBar().clearMessage()
            if ok:
                QMessageBox.information(self.win, APP_NAME, f"{m.name} is installed.")
            else:
                r = QMessageBox.warning(self.win, APP_NAME, f"Installing {m.name} didn't work:\n\n{out[-600:]}\n\n"
                                        "Open the download page to install it by hand?",
                                        QMessageBox.Open | QMessageBox.Close)
                if r == QMessageBox.Open:
                    QDesktopServices.openUrl(QUrl(m.url))

    def sign_in(self) -> bool:
        d = SignInDialog(self.settings, self.win)
        while d.exec():
            v = d.values()
            server, user, token = v["server"], v["user"], v["token"]
            try:
                f = forges.make(v["kind"], server, token or None, **v["options"])
                me = f.me()
                if v["kind"] == "plain":
                    f.repos_visible()   # at least one address listed
            except ForgeError as e:
                QMessageBox.warning(self.win, "Sign in", str(e))
                continue
            if user and v["kind"] != "plain" and me.get("login", "").lower() != user.lower():
                QMessageBox.warning(self.win, "Sign in", f"That token belongs to {me.get('login')}, not {user}.")
                continue
            self.settings.kind, self.settings.server, self.settings.username = v["kind"], server, me["login"]
            self.settings.options = v["options"]
            self.settings.remember_account()
            self.settings.save()
            set_token(self.settings.account_key(), token)
            self.lib = Library(self.settings, token)
            self.refresh(first=True)
            return True
        return False

    def _tray(self):
        self.tray = QSystemTrayIcon(app_icon(), self.app)
        m = QMenu()
        for text, fn in (("Open library", self.show_window), ("Approvals", lambda: self.on_action("approvals", {})),
                         ("Sync all downloaded", self.sync_all),
                         ("Settings", lambda: self.on_action("settings", {})),
                         ("Check for updates", lambda: self.check_update(manual=True)), (None, None), ("Quit", self.quit)):
            if text is None:
                m.addSeparator()
                continue
            a = QAction(text, m)
            a.triggered.connect(fn)
            m.addAction(a)
        self.tray.setContextMenu(m)
        self.tray.setToolTip(APP_NAME)
        self.tray.activated.connect(lambda r: self.show_window() if r == QSystemTrayIcon.Trigger else None)
        self.tray.show()

    # --- updating the app itself ----------------------------------------------------------------
    def start_updates(self):
        """Check now and every few hours; install whatever is newer as soon as nothing is in progress."""
        self.update_timer = QTimer(self.app)
        self.update_timer.timeout.connect(self.check_update)
        self.update_timer.start(4 * 3600 * 1000)
        QTimer.singleShot(30_000, self.check_update)

    def check_update(self, manual: bool = False):
        if not updater.packaged():
            if manual:
                self.notify("Updates", "Running from source: updates come from git, not releases.")
            return
        if not manual and not self.settings.extra.get("auto_update", True):
            return
        token = get_token(self.settings.username) if self.settings.username else None

        def work():
            rel = updater.latest(token)
            if not rel:
                return None
            return rel, updater.download(rel, token)

        def done(r):
            if not r:
                if manual:
                    self.notify("Up to date", updater.describe())
                return
            rel, new = r
            self.ready_update = (rel, new)
            self.install_when_idle()

        def failed(err):
            if manual:
                self.notify("Update failed", str(err), error=True)
        self.job("Checking for updates", work, done, quiet=True, on_error=failed)

    def install_when_idle(self):
        """Swap in the new version once no download, save or dialog is in progress."""
        rel, new = self.ready_update
        busy = self.pool.activeThreadCount() > 0 or QApplication.activeModalWidget() is not None
        if busy:
            QTimer.singleShot(60_000, self.install_when_idle)
            return
        try:
            updater.apply(new)
        except updater.UpdateError as err:
            self.notify("Update ready, not installed", str(err), error=True)
            return
        self.notify("Updating", f"Installing version {rel['version']}. The app restarts in a few seconds.")
        QTimer.singleShot(1500, self.quit)

    def show_window(self):
        self.win.show()
        self.win.raise_()
        self.win.activateWindow()

    def quit(self):
        self.listener.stop()
        if self.observer:
            self.observer.stop()
        self.tray.hide()
        self.app.quit()

    def notify(self, title: str, text: str, error: bool = False):
        self.tray.showMessage(title, text[:400], QSystemTrayIcon.Critical if error else QSystemTrayIcon.Information, 6000)
        self.win.statusBar().showMessage(f"{title}: {text}"[:300], 10000)

    def job(self, label: str, fn, done=None, quiet: bool = False, on_error=None):
        if not quiet:
            self.win.statusBar().showMessage(label + "…")

        sig = _Sig()
        self._live.add(sig)

        def cb(result, err):
            self._live.discard(sig)
            if err and on_error:
                on_error(err)
            elif err:
                self.notify(label + " failed", err, error=True)
            elif done:
                done(result)
            elif not quiet:
                self.win.statusBar().showMessage(label + " – done", 5000)
        sig.done.connect(cb, Qt.QueuedConnection)
        self.pool.start(Job(fn, sig))

    # --- refresh ----------------------------------------------------------------------------
    def refresh(self, first: bool = False, quiet: bool = False, keep: str | None = None):
        if not self.lib:
            return

        def work():
            if first or not self.connected:
                self.lib.connect()
            self.lib.refresh()
            return True

        def done(_):
            self.connected = True
            self.win.set_features(self.lib.forge.features)
            where = self.settings.server or self.lib.forge.label
            self.win.set_connection(f"{self.lib.login} @ {where}", self.sc_up)
            sel = keep or (self.win.current.repo.full_name if self.win.current else None)
            self.win.set_repos(self.lib.roots(new=True), self.lib.login, sel)
            self.offer_new_folders()
            self.load_thumbnails()
            self.write_bridge()
            if first:
                self.start_watcher()
            self.load_changes()
        self.job("Refreshing", work, done, quiet=quiet)

    # --- approvals --------------------------------------------------------------------------
    def load_changes(self):
        def work():
            released = self.lib.release_finished_locks()
            days = int(self.settings.extra.get("lock_expiry_days", 7))
            expired = []
            if time.time() - self.__dict__.get("_last_expiry", 0) > 3600:
                self.__dict__["_last_expiry"] = time.time()
                expired = self.lib.expire_locks(days)
            self.__dict__["_expired"] = (days, expired)
            return self.lib.change_requests(), released

        def done(r):
            self.changes, released = r
            days, expired = self.__dict__.pop("_expired", (0, []))
            if expired:
                self.notify("Old locks released", f"Locks older than {days} days:\n" + "\n".join(expired[:8]))
            waiting = [c for c in self.changes if c["can_approve"] and c["status"] != "sent back"]
            self.win.set_approvals_count(len(waiting))
            if released:
                self.notify("Approved changes", "Released your locks on " + ", ".join(released))
            for c in self.changes:   # tell the author once when a change is sent back
                key = f"{c['repo']}#{c['number']}@{c['head_sha']}"
                if c["mine"] and c["status"] == "sent back" and key not in self._told:
                    self._told.add(key)
                    self.notify("Change sent back", f"{c['repo']}: {c['notes'] or c['title']}", error=True)
            if self.approvals and self.approvals.isVisible():
                self.approvals.set_changes(self.changes)
        self.job("Checking approvals", work, done, quiet=True)

    def show_approvals(self):
        if self.approvals is None:
            self.approvals = ApprovalsWindow()
            self.approvals.setWindowIcon(app_icon())
            self.approvals.act.connect(self.on_approval_action)
        self.approvals.set_changes(self.changes)
        self.approvals.show()
        self.approvals.raise_()
        self.approvals.activateWindow()
        self.load_changes()

    @Slot(str, object, object)
    def on_approval_action(self, name: str, c, extra):
        w = self.approvals
        if name == "refresh":
            self.load_changes()
        elif name == "select" and c:
            self.job("Loading change", lambda: self.lib.change_files(c), lambda files: w.set_files(c, files), quiet=True)
        elif name == "file" and c and extra:
            self.preview_gen += 1
            gen = self.preview_gen
            f = extra

            def side(full, path, ref):
                try:
                    return preview.make(self.lib.version_file(full, path, ref), self.settings.extra.get("solidcraft_cli", ""))
                except Exception as e:
                    return preview.Preview("message", message=str(e))

            def work():
                before = (preview.Preview("message", message="New file: nothing before it.") if f["status"] == "added"
                          else side(c["repo"], f["old"], c["base"]))
                after = (preview.Preview("message", message="Deleted by this change.") if f["status"] == "removed"
                         else side(c["head_repo"], f["path"], c["head_sha"]))
                return before, after

            def done(r):
                if gen == self.preview_gen and w.current is c:
                    w.before.show_preview(r[0])
                    w.after.show_preview(r[1])
            self.job("Preview", work, done, quiet=True)
        elif name == "approve" and c:
            self.job("Approving", lambda: self.lib.approve(c, extra or ""),
                     lambda out: (self.notify("Approved", out), self.load_changes(), self.pull_if_cloned(c["repo"])))
        elif name == "send_back" and c:
            self.job("Sending back", lambda: self.lib.send_back(c, extra or ""),
                     lambda out: (self.notify("Sent back", out), self.load_changes()))
        elif name == "withdraw" and c:
            if QMessageBox.question(w, "Withdraw", f"Withdraw “{c['title']}”? Your saved work stays on your branch.") \
                    == QMessageBox.Yes:
                self.job("Withdrawing", lambda: self.lib.withdraw(c),
                         lambda out: (self.notify("Withdrawn", out), self.load_changes()))
        elif name == "web" and c:
            webbrowser.open(c["url"])

    def pull_if_cloned(self, full: str):
        e = self.lib.entries.get(full)
        if e and e.cloned:
            self.job(f"Pulling {full}", lambda: self.lib.pull(e), lambda _: self.after_change(e), quiet=True)

    def load_thumbnails(self):
        if not self.win.show_thumbs.isChecked():
            return
        cli = self.settings.extra.get("solidcraft_cli", "")
        for e in list(self.lib.entries.values()):
            if e.repo.full_name in self._thumb_tried:
                continue
            self._thumb_tried.add(e.repo.full_name)

            def work(e=e):
                try:
                    return e.repo.full_name, self.lib.thumbnail(e, cli)
                except Exception:
                    return e.repo.full_name, None

            def done(r):
                full, png = r
                if png:
                    self.win.set_thumbnail(full, str(png))
                else:
                    self._thumb_tried.discard(full)   # try again on the next refresh
            self.job("Thumbnail", work, done, quiet=True)

    # --- previews ---------------------------------------------------------------------------
    def show_file_preview(self, e: RepoEntry, f: dict):
        self.preview_gen += 1
        gen = self.preview_gen
        rel = f["path"]
        pane = self.win.preview
        pane.caption.setText(rel)
        if Path(rel).suffix.lower() not in preview.PREVIEWABLE:
            pane.message(f"No preview for {Path(rel).suffix or 'this'} files.")
            return
        pane.busy(Path(rel).name)
        local = e.local / rel if e.cloned or e.new else None

        def work():
            try:
                src = local if local and local.exists() else self.lib.version_file(e.repo.full_name, rel, "main")
                return preview.make(src, self.settings.extra.get("solidcraft_cli", ""))
            except Exception as err:
                return preview.Preview("message", message=str(err))

        def done(pv):
            if gen == self.preview_gen:
                pane.show_preview(pv)
        self.job("Preview", work, done, quiet=True)

    def write_bridge(self):
        if self.lib:
            try:
                self.lib.write_bridge(self.connected, self.sc_up)
            except OSError:
                pass

    def start_watcher(self):
        try:
            from watchdog.events import FileSystemEventHandler
            from watchdog.observers import Observer
        except ImportError:
            return
        root = self.settings.library_path
        root.mkdir(parents=True, exist_ok=True)
        ev = self.ev

        class H(FileSystemEventHandler):
            def on_any_event(self, e):
                if e.is_directory:
                    # made, moved in, renamed or deleted: maybe a new project folder
                    if e.event_type in ("created", "moved", "deleted") and not {".git", "_bridge"} & set(Path(e.src_path).parts):
                        ev.folder_change.emit()
                    return
                if e.event_type not in ("modified", "created", "moved"):
                    return
                p = getattr(e, "dest_path", None) or e.src_path
                parts = Path(p).parts
                if ".git" in parts or "_bridge" in parts or Path(p).suffix.lower() not in CAD_SUFFIXES:
                    return
                ev.fs_change.emit(p)
        if self.observer:
            self.observer.stop()
        self.observer = Observer()
        self.observer.schedule(H(), str(root), recursive=True)
        self.observer.daemon = True
        self.observer.start()

    @Slot(str)
    def on_fs_change(self, path: str):
        self.queue_change(path, "disk")
        if self.lib and not self.lib.entry_for_path(path):
            self.look_for_folders()

    # --- folders made by hand ---------------------------------------------------------------
    @Slot()
    def look_for_folders(self):
        """Check for new project folders once things have been quiet for a few seconds (files may still be copying)."""
        if not getattr(self, "_folder_timer", None):
            self._folder_timer = QTimer(self.app)
            self._folder_timer.setSingleShot(True)
            self._folder_timer.timeout.connect(self.scan_folders)
        self._folder_timer.start(4000)

    def scan_folders(self):
        if not self.lib or not self.connected:
            return
        before = [(x.repo.full_name, str(x.local)) for x in self.lib.fresh]

        def done(found):
            if [(x.repo.full_name, str(x.local)) for x in found] != before:
                self.win.set_repos(self.lib.roots(new=True), self.lib.login)
            self.offer_new_folders()
        self.job("Looking for new folders", self.lib.new_folders, done, quiet=True)

    def offer_new_folders(self):
        """Ask once about each new folder; "Not now" leaves it as a card that can be added later."""
        asked = self.settings.extra.setdefault("asked_folders", [])
        todo = [x for x in self.lib.fresh if str(x.local) not in asked]
        if not todo:
            return
        if self.prompting:
            self.look_for_folders()
            return
        e = todo[0]
        asked.append(str(e.local))
        self.settings.save()
        self.add_folder(e)
        self.look_for_folders()   # the next one, if there is another

    def add_folder(self, e: RepoEntry):
        if not e.local.is_dir():
            self.look_for_folders()
            return
        self.prompting = True
        d = AddFolderDialog(e.local, e.repo.owner, slug, self.win if self.win.isVisible() else None)
        d.setWindowIcon(app_icon())
        ok = d.exec()
        self.prompting = False
        if not ok:
            return
        name, desc = d.name.text().strip(), d.desc.text().strip()

        def failed(err):
            self.notify(f"{name} wasn't added", err, error=True)
            asked = self.settings.extra.setdefault("asked_folders", [])
            asked.append(str(e.local.with_name(slug(name))))   # it may have been renamed: don't ask again by itself
            self.settings.save()
            self.look_for_folders()
        self.job(f"Adding {name}", lambda: self.lib.add_folder(e, name, desc),
                 lambda ne: (self.notify("Project added", f"{ne.repo.full_name} is on the server."),
                             self.refresh(keep=ne.repo.full_name)), on_error=failed)

    # --- SolidCraft events --------------------------------------------------------------------
    @Slot(str, dict)
    def on_sc_event(self, name: str, params: dict):
        if name == "design.saved" and params.get("path"):
            self.queue_change(params["path"], "solidcraft")

    @Slot(bool)
    def on_sc_state(self, up: bool):
        self.sc_up = up
        if self.lib:
            self.win.set_connection(f"{self.lib.login} @ {self.settings.server}" if self.connected else "Not signed in", up)
        self.write_bridge()

    # --- save → "what changed?" ---------------------------------------------------------------
    def queue_change(self, path: str, source: str):
        if not self.lib or not self.settings.ask_on_save:
            return
        hit = self.lib.entry_for_path(path)
        if not hit:
            return
        e, rel = hit
        if e.local in self.lib.busy_paths:
            return
        if time.time() - self.handled.get(str(Path(path).resolve()), 0) < 15:
            return
        key = e.repo.full_name
        self.pending.setdefault(key, set()).add(rel)
        t = self.pending_timers.get(key)
        if not t:
            t = QTimer(self)
            t.setSingleShot(True)
            t.timeout.connect(lambda k=key: self.prompt_commit(k))
            self.pending_timers[key] = t
        t.start(2500)   # let a save and its exports settle, and give a plugin request time to arrive

    def prompt_commit(self, key: str):
        if self.prompting:
            self.pending_timers[key].start(1500)
            return
        files = sorted(self.pending.pop(key, set()))
        e = self.lib.entries.get(key) if self.lib else None
        if not files or not e:
            return
        files = [f for f in files if time.time() - self.handled.get(str((e.local / f).resolve()), 0) >= 15]
        if not files:
            return
        ref = [f for f in files if is_reference(f)]
        if ref:
            self.lib.git.run(e.local, "checkout", "--", *ref, check=False)
            self.notify("Originals are read only", "Changes to _reference/ files were put back:\n" + "\n".join(ref[:5]),
                        error=True)
        natives = [f for f in files if is_native(f) and not is_reference(f)]
        files = [f for f in files if not is_native(f) and not is_reference(f)]
        if not files:
            if natives:
                self.notify("Saved on this computer only",
                            "Only STEP files are shared. Use Save & Commit in SolidCraft or Save to CAD Library in "
                            "Fusion to save the STEP.")
            return
        native = natives
        self.prompting = True
        d = CommitDialog(key, files, bool(native) and self.sc_up, self.settings.export_step_on_commit)
        d.setWindowIcon(app_icon())
        ok = d.exec()
        self.prompting = False
        if not ok:
            self.notify("Not committed", f"{len(files)} file(s) in {key} stay changed until you commit them.")
            return
        self.commit_files(e, [e.local / f for f in files], d.text(), d.export_step.isChecked())

    def commit_files(self, e: RepoEntry, paths: list[Path], message: str, export_step: bool):
        steps: list[Path] = []
        if export_step:
            for p in paths:
                if p.suffix.lower() in SC_NATIVE:
                    step = p.with_suffix(".step")
                    try:
                        if Path(self.control.info().get("path") or "").resolve() == p.resolve():
                            self.lib.busy_paths.add(e.local)
                            self.control.export_step(str(step))
                            steps.append(step)
                    except SolidCraftError as err:
                        self.notify("STEP copy skipped", str(err), error=True)
        for p in paths + steps:
            self.handled[str(p.resolve())] = time.time()

        def done(changed):
            self.report_commit(e, changed, message)
            self.after_change(e)
        self.safe_commit(e, message, paths + steps, done)

    def safe_commit(self, e: RepoEntry, message: str, paths, done):
        """Commit, but if it would undo someone's newer version or touch their locked file, stop and ask."""
        def work():
            try:
                return self.lib.commit(e, message, paths)
            except SaveBlocked as blocked:
                return blocked

        def finish(r):
            if isinstance(r, SaveBlocked):
                self.resolve_blocked(e, r, message, paths, done)
            else:
                done(r)
        self.job(f"Saving to {e.repo.full_name}", work, finish)

    def resolve_blocked(self, e: RepoEntry, b: SaveBlocked, message: str, paths, done):
        lines = []
        for s in b.stale:
            lines.append(f"<b>{s['path']}</b>: <b>{s['who'] or 'someone'}</b> saved a newer version on {s['when']}"
                         + (f" (“{s['message']}”)" if s.get("message") else "")
                         + ". Your copy started from an older version, so saving it would undo their change.")
        for l in b.locked:
            lines.append(f"<b>{l['path']}</b> is locked by <b>{l['owner']}</b>. Only they can save it until they unlock it.")
        box = QMessageBox(self.win)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("Not saved")
        box.setTextFormat(Qt.RichText)
        box.setText("<br><br>".join(lines))
        copy = box.addButton("Save mine as a copy", QMessageBox.AcceptRole) if b.stale else None
        latest = box.addButton("Take the latest (keep mine aside)", QMessageBox.DestructiveRole) if b.stale else None
        box.addButton("Cancel", QMessageBox.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        stale = [s["path"] for s in b.stale]
        if copy is not None and clicked is copy:
            def work():
                made = [self.lib.save_as_copy(e, rel) for rel in stale]
                self.lib.pull(e)
                keep = [p for p in (paths or []) if p.relative_to(e.local).as_posix() not in stale]
                return made, keep
            self.job("Saving as a copy", work,
                     lambda r: self.safe_commit(e, message + " (saved as a copy: " + ", ".join(r[0]) + ")",
                                                [e.local / m for m in r[0]] + r[1] if paths else None, done))
        elif latest is not None and clicked is latest:
            def work():
                kept = [self.lib.discard_mine(e, rel) for rel in stale]
                self.lib.pull(e)
                return kept
            self.job("Taking the latest", work,
                     lambda kept: (self.notify("Took the latest", "Your edits were kept aside in:\n" + "\n".join(kept)),
                                   self.after_change(e)))

    def report_commit(self, e: RepoEntry, result, message: str):
        if result == "proposed":
            self.notify("Sent for approval", f"{e.repo.full_name}: {message}\nMain updates when an approver approves it.")
            self.load_changes()
        elif result:
            self.notify("Pushed", f"{e.repo.full_name}: {message}")
        else:
            self.notify("Nothing new", f"{e.repo.full_name} already had these changes.")

    def after_change(self, e: RepoEntry | None = None):
        self.write_bridge()
        if e is not None and self.win.current is e:
            self.load_repo(e)
        self.win.set_repos(self.lib.roots(), self.lib.login, self.win.current.repo.full_name if self.win.current else None)

    # --- window actions -----------------------------------------------------------------------
    def load_repo(self, e: RepoEntry):
        def work():
            return self.lib.files(e), self.lib.load_locks(e), self.lib.history(e)

        def done(r):
            files, locks, hist = r
            self.win.set_files(e, files, locks)
            self.win.set_history(hist)
        self.job(f"Loading {e.repo.full_name}", work, done, quiet=True)

    @Slot(str, object)
    def on_action(self, name: str, p):
        p = p or {}
        e: RepoEntry | None = p.get("entry") if isinstance(p, dict) else None
        files = p.get("files", []) if isinstance(p, dict) else []
        if name == "settings":
            d = SettingsDialog(self.settings, self.win)
            if d.exec():
                d.apply()
                self.settings.save()
                if self.lib:
                    self.lib.settings = self.settings
                    self.refresh(first=True)
            return
        if name == "sign_in":
            if self.settings.username:
                pass   # keep saved accounts' tokens; the dialog can switch or replace them
            self.sign_in()
            return
        if not self.lib:
            return
        if name == "refresh":
            self.refresh()
        elif name == "rebuild":
            self.win.set_repos(self.lib.roots(), self.lib.login, e.repo.full_name if e else None)
        elif name == "repo_selected" and p:
            self.load_repo(p)
        elif e and e.new and name not in ("file_selected", "show_folder", "new_repo", "approvals", "thumbs"):
            self.add_folder(e)   # everything else needs the project to be on the server first
        elif name == "file_selected" and e and files:
            self.show_file_preview(e, files[0])
            if e.cloned:
                self.job("History", lambda: self.lib.history(e, files[0]["path"]), self.win.set_history, quiet=True)
        elif name == "approvals":
            self.show_approvals()
        elif name == "thumbs":
            self.settings.extra["show_thumbnails"] = bool(p.get("on"))
            self.settings.save()
            if self.settings.extra["show_thumbnails"]:
                self._thumb_tried.clear()
                self.load_thumbnails()
        elif name == "new_repo":
            owners = [self.lib.login] + self.lib.orgs
            d = NewRepoDialog(owners, e.repo.owner if e else self.lib.login, self.win)
            if d.exec() and d.name.text().strip():
                self.job("Creating project", lambda: self.lib.create_repo(d.name.text(), d.desc.text(), d.owner.currentText()),
                         lambda ne: (self.notify("Project created", f"{ne.repo.full_name} – put files in {ne.local}"),
                                     self.refresh(keep=ne.repo.full_name), self.open_folder(ne.local)))
        elif name == "fork" and e:
            target, ok = QInputDialog.getItem(self.win, "Fork", f"Make a copy of {e.repo.full_name} in:",
                                              ["my account"] + self.lib.orgs, 0, False)
            if ok:
                org = None if target == "my account" else target
                self.job("Forking", lambda: self.lib.fork(e, org),
                         lambda f: (self.notify("Forked", f"{f.repo.full_name} is your copy."), self.refresh(keep=f.repo.full_name)))
        elif name == "update_fork" and e:
            self.job("Updating from original", lambda: self.lib.update_from_parent(e),
                     lambda out: (self.notify("Updated", out), self.after_change(e)))
        elif name == "pull_request" and e and e.repo.parent:
            d = PullRequestDialog(e.repo.full_name, e.repo.parent, self.win)
            if d.exec() and d.title.text().strip():
                self.job("Offering changes", lambda: self.lib.pull_request(e, d.title.text(), d.body.toPlainText()),
                         lambda url: (self.notify("Pull request opened", url), webbrowser.open(url) if url else None))
        elif name == "pull" and e and not e.cloned:
            self.choose_folders(e, first=True)
        elif name == "pull" and e:
            self.job("Pulling " + e.repo.full_name, lambda: self.lib.pull(e),
                     lambda out: (self.notify(e.repo.full_name, out), self.after_change(e)))
        elif name == "choose_folders" and e:
            self.choose_folders(e, first=not e.cloned)
        elif name in ("add_folders", "drop_folders") and e and p.get("folders"):
            sel = p["folders"]

            def work():
                cur = self.lib.folders(e) if e.cloned else []
                if name == "add_folders":
                    if cur is None:
                        return "Already downloaded."
                    new = [c for c in cur if not any(c.startswith(s + "/") for s in sel)] + \
                          [s for s in sel if not any(s == c or s.startswith(c + "/") for c in cur if c != ".")]
                else:
                    if cur is None:   # whole repo here: keep every other top folder
                        cur = list(self.lib.folder_sizes(e))
                    new = [c for c in cur if not any(c == s or c.startswith(s + "/") for s in sel)]
                    if any(any(s.startswith(c + "/") for c in cur) for s in sel):
                        raise LibraryError("That folder is part of a bigger downloaded folder. "
                                           "Use Choose folders to download… to untick it.")
                self.lib.set_folders(e, new)
                return ("Downloaded " if name == "add_folders" else "Removed from this computer: ") + ", ".join(sel)
            self.job("Updating folders", work, lambda out: (self.notify(e.repo.full_name, out), self.after_change(e)))
        elif name == "fetch_linked" and e and files:
            rels = [f["path"] for f in files if f.get("local")]

            def work():
                res = {"fetched": [], "missing": []}
                for rel in rels:
                    r = self.lib.fetch_linked(e, rel)
                    res["fetched"] += r["fetched"]
                    res["missing"] += r["missing"]
                return res
            self.job("Downloading linked files", work, lambda r: (self.report_linked(r, always=True), self.after_change(e)))
        elif name == "commit" and e:
            if not e.cloned:
                self.notify("Not downloaded", "Download the repo first.", error=True)
                return
            def ask(found):
                changed, unsent = found
                if not changed and unsent:
                    if QMessageBox.question(self.win, "Save not sent yet",
                                            f"Your last save, \"{unsent}\", hasn't reached the server or isn't waiting "
                                            "for approval.\n\nSend it now?") == QMessageBox.Yes:
                        self.safe_commit(e, unsent, None,
                                         lambda ch: (self.report_commit(e, ch, unsent), self.after_change(e)))
                    return
                if not changed:
                    self.notify(e.repo.full_name, "Nothing has changed since the last save.")
                    return
                d = CommitDialog(e.repo.full_name, changed, False, False, self.win)
                if d.exec():
                    msg = d.text()
                    self.safe_commit(e, msg, None,   # every changed file
                                     lambda ch: (self.report_commit(e, ch, msg), self.after_change(e)))
            def look():
                changed = self.lib.changed_files(e)
                return changed, "" if changed else self.lib.unsent_save(e)
            self.job("Checking changes", look, ask, quiet=True)
        elif name == "open" and e:
            if not files:
                return
            self.open_in_solidcraft(e, files[0]["path"])
        elif name == "open_fusion" and e:
            if not files:
                return
            self.open_in_fusion(e, files[0]["path"])
        elif name == "break_lock" and e and files:
            rel = files[0]["path"]
            owner = next((l["owner"] for l in e.locks if l["path"] == rel), "someone")
            if QMessageBox.question(self.win, "Break lock",
                                    f"Release {owner}'s lock on {rel}?\n\nIf they're still editing it, their next save "
                                    "will be refused when someone else saves a newer version first.") == QMessageBox.Yes:
                self.job("Breaking lock", lambda: self.lib.break_lock(e, rel),
                         lambda out: (self.notify("Lock released", out), self.load_repo(e)))
        elif name in ("lock", "unlock") and e and files:
            rel = files[0]["path"]
            fn = (lambda: self.lib.lock_file(e, rel)) if name == "lock" else (lambda: self.lib.unlock_file(e, rel))
            self.job(name.title(), fn, lambda out: (self.notify(f"{name.title()}ed", rel), self.load_repo(e)))
        elif name == "show_folder" and e:
            if e.cloned or e.new:
                self.open_folder(e.local)
        elif name == "web" and e:
            webbrowser.open(e.repo.html_url)
        elif name == "remove_local" and e and e.cloned:
            self.confirm_remove(e)

    def confirm_remove(self, e: RepoEntry):
        def ask(risks: dict):
            lines = [f"Delete the downloaded copy of <b>{e.repo.full_name}</b> from this computer?",
                     f"<br><small>{e.local}</small><br><br>It stays on the server, and you can download it again any time."]
            if risks["modified"]:
                n = len(risks["modified"])
                lines.append(f"<br><br><b style='color:#d64545'>{n} file(s) have changes that aren't saved to the server "
                             f"and will be lost:</b><br>" + "<br>".join(risks["modified"][:8]))
            if risks["ahead"]:
                lines.append(f"<br><br><b style='color:#d64545'>{risks['ahead']} saved change(s) haven't been sent "
                             f"to the server yet and will be lost.</b>")
            if risks["locks"]:
                lines.append(f"<br><br>You have {len(risks['locks'])} file(s) locked here; they'll be unlocked.")
            box = QMessageBox(self.win)
            box.setWindowTitle("Remove from this computer")
            box.setIcon(QMessageBox.Warning if risks["modified"] or risks["ahead"] else QMessageBox.Question)
            box.setTextFormat(Qt.RichText)
            box.setText("".join(lines))
            go = box.addButton("Delete anyway" if risks["modified"] or risks["ahead"] else "Remove", QMessageBox.DestructiveRole)
            box.addButton("Cancel", QMessageBox.RejectRole)
            box.exec()
            if box.clickedButton() is go:
                self.job(f"Removing {e.repo.full_name}", lambda: self.lib.remove_local(e),
                         lambda out: (self.notify("Removed from this computer", out), self.refresh(keep=e.repo.full_name)))
        self.job("Checking", lambda: self.lib.removal_risks(e), ask, quiet=True)

    def choose_folders(self, e: RepoEntry, first: bool):
        """Pick the folders of a repo to have on this computer (a repo without folders just downloads)."""
        def work():
            return self.lib.files(e), self.lib.has_folders(e)

        def done(r):
            files, has_folders = r
            if not has_folders:
                if first:
                    self.job("Downloading " + e.repo.full_name, lambda: self.lib.pull(e),
                             lambda out: (self.notify(e.repo.full_name, out), self.after_change(e)))
                else:
                    self.notify(e.repo.full_name, "This project has no folders; it downloads whole.")
                return
            d = FolderPicker(e.repo.full_name, files, self.lib.folders(e) if e.cloned else [], self.win)
            if not d.exec():
                return
            chosen = d.chosen()
            self.job("Downloading " + e.repo.full_name, lambda: self.lib.set_folders(e, chosen),
                     lambda _: (self.notify(e.repo.full_name, "Everything is here." if chosen is None else
                                            "Downloaded: " + ", ".join("top files" if c == "." else c for c in chosen)),
                                self.after_change(e)))
        self.job("Reading folders", work, done)

    def report_linked(self, r: dict, always: bool = False):
        if r["missing"]:
            self.notify("Some linked files are missing",
                        "Not found on the server or outside the library:\n" + "\n".join(r["missing"][:8]), error=True)
        elif r["fetched"]:
            self.notify("Linked files downloaded", "\n".join(r["fetched"][:8]) + (" …" if len(r["fetched"]) > 8 else ""))
        elif always:
            self.notify("Linked files", "Everything this file links to is already here.")

    def open_in_solidcraft(self, e: RepoEntry, rel: str):
        def work():
            fresh = self.lib.ensure_path(e, rel)   # downloads just this file's folder when needed
            if not fresh and self.settings.auto_pull_on_open:
                try:
                    self.lib.pull(e)
                except Exception:
                    pass   # offline or local changes: open what's here
            linked = {"fetched": [], "missing": []}
            try:
                linked = self.lib.fetch_linked(e, rel)
            except Exception as err:
                linked["missing"].append(f"(couldn't check links: {err})")
            note = ""
            if self.settings.lock_on_open:
                try:
                    self.lib.lock_file(e, rel)
                except Exception as err:
                    if "already" not in str(err).lower() or self.lib.login not in str(err):
                        owner = next((l["owner"] for l in self.lib.load_locks(e) if l["path"] == rel), "")
                        note = (f"Read only: {owner} has it locked." if owner and owner != self.lib.login
                                else "" if owner == self.lib.login else f"Not locked: {err}")
            path = str(e.local / rel)
            try:
                self.control.open(path)
                try:
                    doc = self.control.info().get("document_id")
                    if doc:
                        self.sc_docs[doc] = (e.repo.full_name, rel)
                except SolidCraftError:
                    pass
            except SolidCraftError:
                self.launch_solidcraft(path)
            return path, note, linked

        def done(r):
            path, note, linked = r
            self.notify("Opened" + (" (read only)" if note.startswith("Read only") else ""), note or path,
                        error=bool(note))
            self.report_linked(linked)
            self.after_change(e)
        self.job(f"Opening {rel}", work, done)

    def open_in_fusion(self, e: RepoEntry, rel: str):
        if not fusion.installed():
            self.notify("Fusion isn't installed", "Install Autodesk Fusion on this computer first.", error=True)
            return

        def work():
            self.lib.ensure_path(e, rel)
            if self.settings.auto_pull_on_open:
                try:
                    self.lib.pull(e)
                except Exception:
                    pass
            linked = {"fetched": [], "missing": []}
            try:
                linked = self.lib.fetch_linked(e, rel)
            except Exception:
                pass
            note = ""
            if self.settings.lock_on_open and not is_reference(rel):
                try:
                    self.lib.lock_file(e, rel)
                except Exception as err:
                    note = f"Read only: {err}"
            fusion.ensure_addin(self.settings.library_path)
            fusion.request_open(self.settings.library_path, e.local / rel)
            started = False
            if not fusion.running():
                fusion.launch()
                started = True
            return note, linked, started

        def done(r):
            note, linked, started = r
            msg = note or (f"{rel} opens in Fusion" + (" once it has started." if started else "."))
            msg += " Save it back with File › Save to CAD Library." if not note and not is_reference(rel) else ""
            self.notify("Opening in Fusion" + (" (read only)" if note else ""), msg, error=bool(note))
            self.report_linked(linked)
            self.after_change(e)
        self.job(f"Opening {rel} in Fusion", work, done)

    def launch_solidcraft(self, path: str):
        if sys.platform == "darwin":
            subprocess.Popen(["open", "-a", "SolidCraft", path])
        elif sys.platform == "win32":
            os.startfile(path)   # .sc is registered to SolidCraft by its installer
        else:
            for exe in ("solidcraft", "SolidCraft"):
                try:
                    subprocess.Popen([exe, path])
                    return
                except FileNotFoundError:
                    continue
            subprocess.Popen(["xdg-open", path])

    def open_folder(self, path: Path):
        if sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        elif sys.platform == "win32":
            os.startfile(str(path))
        else:
            subprocess.Popen(["xdg-open", str(path)])

    def sync_all(self):
        if not self.lib:
            return

        def work():
            n = 0
            for e in list(self.lib.entries.values()):
                if e.cloned:
                    self.lib.pull(e)
                    n += 1
            return n
        self.job("Syncing", work, lambda n: (self.notify("Synced", f"{n} downloaded repos are up to date."), self.after_change()))

    # --- bridge: requests written by the SolidCraft plugin ------------------------------------
    def poll_bridge(self):
        if not self.lib:
            return
        req_dir = self.settings.bridge_path / "requests"
        if not req_dir.is_dir():
            return
        for f in sorted(req_dir.glob("*.json")):
            try:
                req = json.loads(f.read_text("utf-8"))
            except (OSError, ValueError):
                if time.time() - f.stat().st_mtime > 30:
                    f.unlink(missing_ok=True)
                continue
            f.unlink(missing_ok=True)
            try:
                self.handle_request(req)
            except Exception as err:
                self.notify("SolidCraft request failed", str(err), error=True)

    def save_step_from_solidcraft(self, info: dict, known, req: dict):
        """STEP is the master: write the open design back to its library STEP (no folder picking), then share it."""
        from PySide6.QtWidgets import QFileDialog
        target = None
        if known:
            e = self.lib.entries.get(known[0])
            if e:
                target = e.local / known[1]
        elif info.get("path") and is_native(info["path"]):
            target = Path(info["path"]).with_suffix(".step")
        if target is None:
            got, _ = QFileDialog.getSaveFileName(self.win, "Save STEP into the CAD Library",
                                                 str(self.settings.library_path), "STEP (*.step *.stp)")
            if not got:
                return
            target = Path(got) if Path(got).suffix.lower() in MASTER_SUFFIXES else Path(got + ".step")
        hit = self.lib.entry_for_path(str(target))
        if not hit:
            self.notify("Not in the library", f"{target} isn't inside a downloaded project in "
                        f"{self.settings.library_path}.", error=True)
            return
        e, rel = hit
        try:
            self.lib.busy_paths.add(e.local)
            self.control.export_step(str(target))
        except SolidCraftError as err:
            self.notify("STEP export failed", str(err), error=True)
            return
        if info.get("document_id"):
            self.sc_docs[info["document_id"]] = (e.repo.full_name, rel)
        self.handled[str(target.resolve())] = time.time()
        self.pending.get(e.repo.full_name, set()).discard(rel)
        self.commit_files(e, [target], req.get("message") or "Update", False)

    def handle_current(self, a: str, req: dict):
        """Requests about the design open in SolidCraft: its path comes over the control channel."""
        try:
            info = self.control.info()
        except SolidCraftError as err:
            self.notify("SolidCraft not reachable", str(err), error=True)
            return
        path = info.get("path")
        known = self.sc_docs.get(info.get("document_id") or "")
        if a == "commit_current" and (known or not path or is_native(path)):
            self.save_step_from_solidcraft(info, known, req)
            return
        if not path:
            self.notify("Not saved yet", "Save the design into a repo folder in your CAD Library first "
                        f"({self.settings.library_path}).", error=True)
            return
        hit = self.lib.entry_for_path(path)
        if not hit:
            self.notify("Not in the library", f"{path} isn't in a downloaded repo under {self.settings.library_path}. "
                        "Use Save As into a repo folder (or New project) first.", error=True)
            return
        e, rel = hit
        p = e.local / rel
        if a == "commit_current":
            self.pending.get(e.repo.full_name, set()).discard(rel)
            self.handled[str(p.resolve())] = time.time()
            if info.get("unsaved"):
                try:
                    self.lib.busy_paths.add(e.local)
                    self.control.execute("file.save")
                except SolidCraftError as err:
                    self.notify("Save failed", str(err), error=True)
                    return
            self.commit_files(e, [p], req.get("message") or "Update", bool(req.get("export_step")))
        elif a == "pull_current":
            if info.get("unsaved"):
                self.notify("Unsaved changes", "Save (and commit) before pulling, so nothing is lost.", error=True)
                return

            def reopen(out):
                self.notify(e.repo.full_name, out)
                try:
                    self.control.open(str(p))
                except SolidCraftError:
                    pass
                self.after_change(e)
            self.job(f"Pulling {e.repo.full_name}", lambda: self.lib.pull(e), reopen)
        else:
            self.on_action(a.split("_")[0], {"entry": e, "files": [{"path": rel}]})

    def _entry(self, req: dict) -> tuple[RepoEntry | None, str | None]:
        if req.get("path"):
            hit = self.lib.entry_for_path(req["path"])
            if hit:
                return hit
        if req.get("repo"):
            return self.lib.entries.get(req["repo"]), None
        return None, None

    def handle_request(self, req: dict):
        a = req.get("action")
        if a in ("commit_current", "pull_current", "lock_current", "unlock_current"):
            self.handle_current(a, req)
            return
        e, rel = self._entry(req)
        if a == "open" and e and not (rel or req.get("file")):
            a = "pull"   # a repo row that isn't downloaded yet: download it
        if a == "commit":
            if not e:
                self.notify("Not in the library", f"{req.get('path')} isn't inside {self.settings.library_path}, so it can't be committed.", error=True)
                return
            path = e.local / rel
            self.pending.get(e.repo.full_name, set()).discard(rel)
            self.handled[str(path.resolve())] = time.time()
            self.commit_files(e, [path], req.get("message") or "Update", bool(req.get("export_step")))
        elif a == "pull" and e:
            self.on_action("pull", {"entry": e})
        elif a in ("lock", "unlock") and e and rel:
            self.on_action(a, {"entry": e, "files": [{"path": rel}]})
        elif a == "open" and e:
            self.open_in_solidcraft(e, rel or req.get("file", ""))
        elif a == "clone" and e:
            self.on_action("pull", {"entry": e})
        elif a == "fork" and e:
            self.job("Forking", lambda: self.lib.fork(e, req.get("org") or None),
                     lambda f: (self.notify("Forked", f.repo.full_name), self.refresh(keep=f.repo.full_name)))
        elif a == "update_fork" and e:
            self.on_action("update_fork", {"entry": e})
        elif a == "new_repo" and req.get("name"):
            self.job("Creating project", lambda: self.lib.create_repo(req["name"], req.get("description", ""), req.get("owner") or None),
                     lambda ne: (self.notify("Project created", f"{ne.repo.full_name} – save designs into {ne.local}"), self.refresh(keep=ne.repo.full_name)))
        elif a == "sync":
            self.refresh()
        elif a == "show":
            self.show_window()
            if e:
                self.win.set_repos(self.lib.roots(), self.lib.login, e.repo.full_name)
        else:
            self.notify("Unknown request", json.dumps(req)[:200], error=True)


def main():
    if "--selftest" in sys.argv:   # checks the packaged app has everything previews need
        import numpy, ezdxf, pyqtgraph.opengl  # noqa: F401
        from ezdxf.addons.drawing.pyqt import PyQtBackend  # noqa: F401
        from PySide6.QtSvgWidgets import QGraphicsSvgItem  # noqa: F401
        print("selftest ok; solidcraft-cli:", preview.find_solidcraft_cli() or "not found",
              "; dwg:", (preview.find_dwg_converter() or ("none",))[0])
        return
    if "--update" in sys.argv:
        sys.exit(updater.run_cli(None))
    if "--version" in sys.argv:
        print(__version__)
        return
    QApplication.setApplicationName(APP_NAME)
    QApplication.setQuitOnLastWindowClosed(False)
    app = QApplication(sys.argv)
    app.setWindowIcon(app_icon())
    from .ui import theme
    theme.apply(app)
    try:
        app.styleHints().colorSchemeChanged.connect(lambda *_: theme.apply(app))
    except AttributeError:
        pass
    c = Controller(app)
    QTimer.singleShot(0, c.start)
    sys.exit(app.exec())
