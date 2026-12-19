"""Previews of library files, made off the UI thread and cached by content.

- 3D (STEP, STP, SC, STL, 3MF, IGES): SolidCraft's own command-line tool (`solidcraft-cli`, shipped with
  SolidCraft) turns the file into an STL mesh; the companion draws the mesh.
- DXF: read with ezdxf, drawn in the pane.
- DWG: converted to DXF by the ODA File Converter (free, optional) or LibreDWG's dwg2dxf, if installed.
- SVG: drawn directly by Qt.
"""
from __future__ import annotations

import glob
import hashlib
import os
import shutil
import struct
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .config import config_dir

MESH_SUFFIXES = {".step", ".stp", ".sc", ".solidcraft", ".stl", ".3mf", ".iges", ".igs"}
DRAWING_SUFFIXES = {".dxf", ".dwg"}
IMAGE_SUFFIXES = {".svg", ".png", ".jpg", ".jpeg"}
PREVIEWABLE = MESH_SUFFIXES | DRAWING_SUFFIXES | IMAGE_SUFFIXES

MAX_TRIANGLES = 1_200_000   # above this SolidCraft is asked again for a coarser mesh


class PreviewError(Exception):
    pass


@dataclass
class Preview:
    kind: str            # "mesh" | "dxf" | "svg" | "image" | "message"
    path: Path | None = None
    vertices: object = None   # numpy (n,3) float32, for mesh
    faces: object = None      # numpy (m,3) uint32, for mesh
    message: str = ""


def _no_window() -> dict:
    if sys.platform == "win32":
        return {"creationflags": 0x08000000}   # CREATE_NO_WINDOW
    return {}


def _first(paths) -> str | None:
    for p in paths:
        for hit in sorted(glob.glob(os.path.expandvars(os.path.expanduser(p))), reverse=True):
            if os.path.isfile(hit):
                return hit
    return None


def find_solidcraft_cli(override: str = "") -> str | None:
    if override and Path(override).is_file():
        return override
    exe = "solidcraft-cli.exe" if sys.platform == "win32" else "solidcraft-cli"
    hit = shutil.which(exe)
    if hit:
        return hit
    if sys.platform == "darwin":
        return _first(["/Applications/SolidCraft.app/Contents/MacOS/solidcraft-cli",
                       "~/Applications/SolidCraft.app/Contents/MacOS/solidcraft-cli"])
    if sys.platform == "win32":
        return _first([r"%LOCALAPPDATA%\Programs\SolidCraft\solidcraft-cli.exe",
                       r"%ProgramFiles%\SolidCraft\solidcraft-cli.exe",
                       r"%LOCALAPPDATA%\SolidCraft\solidcraft-cli.exe"])
    return _first(["/opt/solidcraft/solidcraft-cli", "/opt/SolidCraft/solidcraft-cli",
                   "~/.local/bin/solidcraft-cli", "/usr/lib/solidcraft/solidcraft-cli"])


def find_dwg_converter() -> tuple[str, str] | None:
    """('oda', path) or ('libredwg', path), or None."""
    oda = shutil.which("ODAFileConverter")
    if not oda:
        if sys.platform == "darwin":
            oda = _first(["/Applications/ODAFileConverter.app/Contents/MacOS/ODAFileConverter"])
        elif sys.platform == "win32":
            oda = _first([r"%ProgramFiles%\ODA\ODAFileConverter*\ODAFileConverter.exe",
                          r"%ProgramFiles(x86)%\ODA\ODAFileConverter*\ODAFileConverter.exe"])
        else:
            oda = _first(["/usr/bin/ODAFileConverter*", "/opt/ODAFileConverter*/ODAFileConverter"])
    if oda:
        return "oda", oda
    lib = shutil.which("dwg2dxf")
    return ("libredwg", lib) if lib else None


def cache_dir() -> Path:
    d = config_dir() / "preview-cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _digest(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:32]


def _is_lfs_pointer(path: Path) -> bool:
    try:
        with open(path, "rb") as f:
            return f.read(40).startswith(b"version https://git-lfs")
    except OSError:
        return False


def trim_cache(limit_mb: int = 500) -> None:
    files = sorted(cache_dir().glob("*"), key=lambda p: p.stat().st_atime)
    total = sum(p.stat().st_size for p in files)
    while files and total > limit_mb * 1024 * 1024:
        p = files.pop(0)
        total -= p.stat().st_size
        p.unlink(missing_ok=True)


def make(path: Path, cli_override: str = "") -> Preview:
    """Build a preview for a local file. Runs in a worker thread: no Qt here."""
    path = Path(path)
    sfx = path.suffix.lower()
    if not path.is_file():
        return Preview("message", message="File not found.")
    if _is_lfs_pointer(path):
        return Preview("message", message="Only a placeholder is downloaded. Pull the repo to preview it.")
    if sfx in (".svg",):
        return Preview("svg", path=path)
    if sfx in (".png", ".jpg", ".jpeg"):
        return Preview("image", path=path)
    if sfx == ".dxf":
        return Preview("dxf", path=path)
    if sfx == ".dwg":
        return Preview("dxf", path=_dwg_to_dxf(path))
    if sfx in MESH_SUFFIXES:
        stl = path if sfx == ".stl" else _to_stl(path, cli_override)
        v, f = load_stl(stl)
        return Preview("mesh", path=path, vertices=v, faces=f)
    return Preview("message", message=f"No preview for {sfx or 'this'} files.")


def _stl_count(p: Path) -> int:
    with open(p, "rb") as f:
        f.seek(80)
        return struct.unpack("<I", f.read(4))[0]


def _stl_diag(p: Path) -> float:
    import numpy as np
    n = _stl_count(p)
    rec = np.memmap(p, dtype=np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")]), mode="r",
                    offset=84, shape=(n,))
    v = np.asarray(rec["v"]).reshape(-1, 3)
    return float(np.linalg.norm(v.max(axis=0) - v.min(axis=0)))


def _to_stl(path: Path, cli_override: str) -> Path:
    out = cache_dir() / f"{_digest(path)}.stl"
    if out.exists() and out.stat().st_size > 84:
        os.utime(out)
        return out
    _mesh(path, out, ["--quality", "standard"], cli_override)
    # a big assembly (a building) can come out at millions of triangles: ask again, coarser, rather
    # than dropping triangles (which leaves holes)
    for _ in range(3):
        n = _stl_count(out)
        if n <= MAX_TRIANGLES:
            break
        chord = _stl_diag(out) / 4000 * (n / MAX_TRIANGLES)
        _mesh(path, out, ["--chord", f"{min(max(chord, 0.001), 1000):.4f}"], cli_override)
    trim_cache()
    return out


def _mesh(path: Path, out: Path, quality: list[str], cli_override: str) -> None:
    cli = find_solidcraft_cli(cli_override)
    if not cli:
        raise PreviewError("SolidCraft isn't installed here, so 3D files can't be previewed. "
                           "(Set its command-line tool in Settings if it's in an unusual place.)")
    tmp = out.with_suffix(".part.stl")
    try:
        r = subprocess.run([cli, "run", "--in", str(path), "--out", str(tmp), "--quiet", "--allow-errors", *quality],
                           capture_output=True, text=True, timeout=180, **_no_window())
    except subprocess.TimeoutExpired:
        raise PreviewError("SolidCraft took too long to read this file.")
    if r.returncode != 0 or not tmp.exists():
        msg = (r.stderr or r.stdout).strip().splitlines()
        raise PreviewError("SolidCraft couldn't read this file: " + (msg[-1] if msg else f"exit {r.returncode}"))
    tmp.replace(out)


def _dwg_to_dxf(path: Path) -> Path:
    out = cache_dir() / f"{_digest(path)}.dxf"
    if out.exists():
        os.utime(out)
        return out
    conv = find_dwg_converter()
    if not conv:
        raise PreviewError("Install the free ODA File Converter (opendesign.com) to preview DWG files.")
    kind, exe = conv
    with tempfile.TemporaryDirectory() as tin, tempfile.TemporaryDirectory() as tout:
        src = Path(tin) / ("in" + path.suffix)
        shutil.copy2(path, src)
        if kind == "oda":
            cmd = [exe, tin, tout, "ACAD2018", "DXF", "0", "1", src.name]
            res = Path(tout) / "in.dxf"
        else:
            res = Path(tout) / "in.dxf"
            cmd = [exe, "-y", "-o", str(res), str(src)]
        try:
            subprocess.run(cmd, capture_output=True, timeout=180, **_no_window())
        except subprocess.TimeoutExpired:
            raise PreviewError("The DWG converter took too long.")
        if not res.exists():
            raise PreviewError("The DWG converter couldn't read this file.")
        shutil.move(str(res), out)
    return out


def load_stl(path: Path):
    """STL (binary or ASCII) to (vertices, faces) numpy arrays, vertices shared by index."""
    import numpy as np
    data = Path(path).read_bytes()
    tris = None
    if len(data) >= 84:
        n = struct.unpack_from("<I", data, 80)[0]
        if 84 + n * 50 == len(data):
            rec = np.frombuffer(data, dtype=np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")]),
                                count=n, offset=84)
            tris = rec["v"].astype(np.float32)
    if tris is None:
        pts = [list(map(float, ln.split()[1:4])) for ln in data.decode("ascii", "ignore").splitlines()
               if ln.strip().startswith("vertex")]
        if not pts:
            raise PreviewError("The mesh is empty.")
        tris = np.array(pts, dtype=np.float32).reshape(-1, 3, 3)
    flat = tris.reshape(-1, 3)
    verts, inv = np.unique(np.round(flat, 4), axis=0, return_inverse=True)
    faces = inv.reshape(-1, 3).astype(np.uint32)
    return verts.astype(np.float32), faces


THUMB_W, THUMB_H = 96, 72
THUMB_ORDER = (".step", ".stp", ".sc", ".solidcraft", ".3mf", ".stl", ".iges", ".igs", ".svg")


def pick_thumbnail_file(paths: list[str]) -> str | None:
    """The file that best shows what a repo is: a STEP first, then native, meshes, then SVG."""
    best = None
    for p in paths:
        sfx = Path(p).suffix.lower()
        if sfx in THUMB_ORDER and (best is None or THUMB_ORDER.index(sfx) < THUMB_ORDER.index(Path(best).suffix.lower())):
            best = p
    return best


def thumb_path(key: str) -> Path:
    d = cache_dir() / "thumbs"
    d.mkdir(exist_ok=True)
    return d / f"{key}.png"


def thumbnail(src: Path, key: str, cli_override: str = "") -> Path:
    """A small picture of a file, cached under key (the file's git blob id, so it's redrawn only when it changes)."""
    out = thumb_path(key)
    if out.exists():
        return out
    if _is_lfs_pointer(src):
        raise PreviewError("placeholder")
    sfx = src.suffix.lower()
    if sfx == ".svg":
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QImage, QPainter
        from PySide6.QtSvg import QSvgRenderer
        r = QSvgRenderer(str(src))
        img = QImage(THUMB_W * 2, THUMB_H * 2, QImage.Format_ARGB32)
        img.fill(Qt.transparent)
        p = QPainter(img)
        r.setAspectRatioMode(Qt.KeepAspectRatio)
        r.render(p)
        p.end()
        img.save(str(out))
        return out
    cli = find_solidcraft_cli(cli_override)
    if not cli:
        raise PreviewError("SolidCraft isn't installed here.")
    tmp = out.with_suffix(".part.png")
    try:
        subprocess.run([cli, "snapshot", "--in", str(src), "--out", str(tmp), "--width", str(THUMB_W * 2),
                        "--height", str(THUMB_H * 2), "--view", "iso", "--no-grid", "--no-axes", "--transparent"],
                       capture_output=True, timeout=180, **_no_window())
    except subprocess.TimeoutExpired:
        raise PreviewError("took too long")
    if not tmp.exists():
        raise PreviewError("SolidCraft couldn't draw it")
    tmp.replace(out)
    return out
