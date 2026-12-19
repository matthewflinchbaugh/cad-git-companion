"""CAD Library add-in for Fusion, installed and kept up to date by the CAD Library companion app.

- Opens files the companion asks for (it drops requests in <library>/_bridge/fusion/), and remembers on the
  Fusion document which library file it came from.
- "Save to CAD Library" (File menu and Utilities > Add-ins) exports the STEP straight back to that file,
  asks what changed, and hands the save to the companion, which checks for newer versions, uploads it or
  sends it for approval.
"""
import json
import pathlib
import threading
import time
import traceback

import adsk.core
import adsk.fusion

APP = None
UI = None
HANDLERS = []
STOP = threading.Event()
POLL_EVENT = "CADLibraryPoll"
CMD_ID = "CADLibrarySave"
ATTR_GROUP, ATTR_NAME = "CADLibrary", "path"
CONFIG = pathlib.Path(__file__).with_name("config.json")


def _config() -> dict:
    try:
        return json.loads(CONFIG.read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def _library():
    lib = _config().get("library")
    return pathlib.Path(lib) if lib else None


def _request(action: str, **fields) -> None:
    lib = _library()
    q = lib / "_bridge" / "requests"
    q.mkdir(parents=True, exist_ok=True)
    body = dict(fields, action=action, source="fusion")
    tmp = q / f".{time.time_ns()}-{action}.tmp"
    tmp.write_text(json.dumps(body), "utf-8")
    tmp.replace(q / f"{time.time_ns()}-{action}.json")


# --- opening files the companion asks for --------------------------------------------------------
def _open(path: str) -> None:
    p = pathlib.Path(path)
    im = APP.importManager
    ext = p.suffix.lower()
    if ext in (".step", ".stp"):
        opts = im.createSTEPImportOptions(str(p))
    elif ext == ".f3d":
        opts = im.createFusionArchiveImportOptions(str(p))
    elif ext in (".iges", ".igs"):
        opts = im.createIGESImportOptions(str(p))
    elif ext == ".stl":
        opts = im.createSTLImportOptions(str(p))
    else:
        UI.messageBox(f"Fusion can't open {p.name} from the CAD Library.")
        return
    doc = im.importToNewDocument(opts)
    doc = doc or APP.activeDocument
    if doc and ext in (".step", ".stp"):
        doc.attributes.add(ATTR_GROUP, ATTR_NAME, str(p))


def _poll() -> None:
    lib = _library()
    if not lib:
        return
    q = lib / "_bridge" / "fusion"
    if not q.is_dir():
        return
    for f in sorted(q.glob("*.open.json")):
        try:
            req = json.loads(f.read_text("utf-8"))
        except (OSError, ValueError):
            req = {}
        try:
            f.unlink()
        except OSError:
            continue
        if req.get("path"):
            try:
                _open(req["path"])
            except Exception:
                UI.messageBox("CAD Library couldn't open the file:\n" + traceback.format_exc()[-600:])


class _PollThread(threading.Thread):
    def run(self):
        while not STOP.wait(2):
            try:
                APP.fireCustomEvent(POLL_EVENT, "")
            except Exception:
                pass


class _PollHandler(adsk.core.CustomEventHandler):
    def notify(self, args):
        try:
            _poll()
        except Exception:
            pass


# --- Save to CAD Library -------------------------------------------------------------------------
def _save() -> None:
    lib = _library()
    if not lib:
        UI.messageBox("The CAD Library companion app hasn't been set up on this computer yet.")
        return
    doc = APP.activeDocument
    design = adsk.fusion.Design.cast(APP.activeProduct)
    if not doc or not design:
        UI.messageBox("Open a design first.")
        return
    attr = doc.attributes.itemByName(ATTR_GROUP, ATTR_NAME)
    path = attr.value if attr else ""
    if not path:
        dlg = UI.createFileDialog()
        dlg.title = "Save STEP into the CAD Library"
        dlg.filter = "STEP (*.step)"
        dlg.initialDirectory = str(lib)
        dlg.initialFilename = f"{doc.name}.step"
        if dlg.showSave() != adsk.core.DialogResults.DialogOK:
            return
        path = dlg.filename
        if not path.lower().endswith((".step", ".stp")):
            path += ".step"
        try:
            pathlib.Path(path).resolve().relative_to(lib.resolve())
        except ValueError:
            UI.messageBox(f"Save inside the CAD Library folder ({lib}) so it can be shared.")
            return
        doc.attributes.add(ATTR_GROUP, ATTR_NAME, path)
    msg, cancelled = UI.inputBox(f"What did you change?\n\n{pathlib.Path(path).name}", "Save to CAD Library", "")
    if cancelled or not msg.strip():
        return
    em = design.exportManager
    if not em.execute(em.createSTEPExportOptions(path)):
        UI.messageBox("Fusion couldn't export the STEP.")
        return
    _request("commit", path=path, message=msg.strip())
    UI.messageBox(f"Saved {pathlib.Path(path).name}.\nThe CAD Library app is uploading it (or sending it for approval).",
                  "Save to CAD Library")


class _SaveExecute(adsk.core.CommandEventHandler):
    def notify(self, args):
        try:
            _save()
        except Exception:
            UI.messageBox("Save to CAD Library failed:\n" + traceback.format_exc()[-600:])


class _SaveCreated(adsk.core.CommandCreatedEventHandler):
    def notify(self, args):
        h = _SaveExecute()
        args.command.execute.add(h)
        HANDLERS.append(h)


def _places():
    """Where the button goes: the File menu and Utilities > Add-ins."""
    out = []
    qat = UI.toolbars.itemById("QAT")
    fm = qat.controls.itemById("FileSubMenuCommand") if qat else None
    if fm:
        out.append(fm.controls)
    for pid in ("SolidScriptsAddinsPanel", "UtilityPanel"):
        panel = UI.allToolbarPanels.itemById(pid)
        if panel:
            out.append(panel.controls)
            break
    return out


def run(context):
    global APP, UI
    APP = adsk.core.Application.get()
    UI = APP.userInterface
    try:
        cmd = UI.commandDefinitions.itemById(CMD_ID) or UI.commandDefinitions.addButtonDefinition(
            CMD_ID, "Save to CAD Library", "Save this design as STEP back to its CAD Library file and share it.")
        h = _SaveCreated()
        cmd.commandCreated.add(h)
        HANDLERS.append(h)
        for i, controls in enumerate(_places()):
            if not controls.itemById(CMD_ID):
                c = controls.addCommand(cmd)
                if i > 0:   # only toolbar panels can promote a button; the File menu can't
                    try:
                        c.isPromoted = True
                    except RuntimeError:
                        pass
        ev = APP.registerCustomEvent(POLL_EVENT)
        ph = _PollHandler()
        ev.add(ph)
        HANDLERS.append(ph)
        STOP.clear()
        _PollThread(daemon=True).start()
    except Exception:
        try:
            pathlib.Path(__file__).with_name("error.log").write_text(traceback.format_exc(), "utf-8")
        except OSError:
            pass


def stop(context):
    STOP.set()
    try:
        for controls in _places():
            c = controls.itemById(CMD_ID)
            if c:
                c.deleteMe()
        d = UI.commandDefinitions.itemById(CMD_ID)
        if d:
            d.deleteMe()
        APP.unregisterCustomEvent(POLL_EVENT)
    except Exception:
        pass
