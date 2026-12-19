"""Find the other files a CAD file needs, so they can be downloaded with it.

- SolidCraft designs (.sc / .solidcraft) are ZIP files; document.json lists linked components under
  `links.<id>.path` (a linked design or STEP file) and drawings list their source designs under
  `sources[].path`. Paths are relative to the design's folder (or absolute).
- STEP assemblies split over several files name the others in DOCUMENT_FILE(...) / EXTERNAL_SOURCE(...).
- Fusion (.f3d) references point at cloud documents, not files, so they can't be followed.
"""
from __future__ import annotations

import json
import re
import zipfile
from pathlib import Path

DESIGN = (".sc", ".solidcraft")
STEP = (".step", ".stp")

_STEP_REF = re.compile(rb"(?:DOCUMENT_FILE|EXTERNAL_SOURCE)\s*\(\s*(?:IDENTIFIER\s*\(\s*)?'([^']+\.(?:stp|step|STP|STEP))'")


def _design_refs(path: Path) -> list[str]:
    try:
        with zipfile.ZipFile(path) as z:
            names = [n for n in z.namelist() if n.endswith("document.json")]
            if not names:
                return []
            doc = json.loads(z.read(names[0]).decode("utf-8", "replace"))
    except (zipfile.BadZipFile, OSError, ValueError, KeyError):
        return []
    out: list[str] = []

    def walk(o):
        if isinstance(o, dict):
            links = o.get("links")
            if isinstance(links, dict):
                out.extend(v["path"] for v in links.values() if isinstance(v, dict) and isinstance(v.get("path"), str))
            src = o.get("sources")
            if isinstance(src, list):
                out.extend(s["path"] for s in src if isinstance(s, dict) and isinstance(s.get("path"), str))
            for v in o.values():
                if isinstance(v, (dict, list)):
                    walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(doc)
    return out


def _step_refs(path: Path) -> list[str]:
    try:
        with open(path, "rb") as f:
            data = f.read(64 * 1024 * 1024)   # references sit in the data section; cap huge files
    except OSError:
        return []
    own = path.name.lower()
    return sorted({m.decode("utf-8", "replace") for m in _STEP_REF.findall(data)
                   if m.decode("utf-8", "replace").lower() != own})


def references(path: Path) -> list[Path]:
    """Absolute paths of the files `path` refers to (whether or not they exist yet)."""
    ext = path.suffix.lower()
    raw = _design_refs(path) if ext in DESIGN else _step_refs(path) if ext in STEP else []
    out: list[Path] = []
    for r in raw:
        p = Path(r.replace("\\", "/"))
        p = p if p.is_absolute() else (path.parent / p)
        out.append(Path(_norm(p)))
    seen, uniq = set(), []
    for p in out:
        if str(p) not in seen:
            seen.add(str(p))
            uniq.append(p)
    return uniq


def _norm(p: Path) -> str:
    """Collapse .. without touching the disk (the file may not be downloaded yet)."""
    parts: list[str] = []
    for part in p.parts:
        if part == "..":
            if len(parts) > 1:
                parts.pop()
        elif part != ".":
            parts.append(part)
    return str(Path(*parts)) if parts else str(p)
