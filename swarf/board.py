# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Swarf contributors
"""A circuit board read from design files: copper per side, outline and holes (all mm).

`load_board(files)` takes uploaded files, as (name, bytes) pairs, and works out what each
one is: a KiCad board, Gerber layers, Excellon drill files, or a .zip of those.
"""

import io
import math
import re
import zipfile

MAX_FILES = 64
MAX_UNZIPPED = 60 * 1024 * 1024


class BoardError(ValueError):
    pass


class Board:
    def __init__(self, name=""):
        self.name = name
        self.copper = {"top": [], "bottom": []}
        self.outline = []      # polylines from the board-edge layer
        self.loops = []        # closed outline loops, after finish()
        self.holes = []
        self.warnings = []
        self.sources = []      # what each file was used as

    def add_copper(self, side, shape):
        self.copper[side].append(shape)

    def warn(self, text):
        if text not in self.warnings:
            self.warnings.append(text)

    def finish(self):
        self.loops, leftover = chain_loops(self.outline)
        if leftover:
            self.warn("The board outline has gaps, so it can't be cut out. Close it in your "
                      "design software.")
        if not self.loops and self.outline:
            self.warn("No closed board outline found.")
        return self

    def bounds(self):
        """(xmin, ymin, xmax, ymax) of the outline, or of everything if there isn't one."""
        pts = [p for loop in self.loops for p in loop]
        if not pts:
            pts = [p for side in self.copper.values() for s in side for p in _corners(s)]
            pts += [p for h in self.holes for p in h.points]
        if not pts:
            raise BoardError("The files don't contain any copper, holes or outline.")
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        return min(xs), min(ys), max(xs), max(ys)

    def summary(self):
        x0, y0, x1, y1 = self.bounds()
        return {
            "name": self.name,
            "size": [round(x1 - x0, 2), round(y1 - y0, 2)],
            "top": len(self.copper["top"]), "bottom": len(self.copper["bottom"]),
            "holes": len(self.holes), "vias": sum(1 for h in self.holes if h.via),
            "outline": bool(self.loops), "sources": self.sources, "warnings": self.warnings,
        }

    def svg(self, side="top", mirror=False, width_px=640):
        """A simple drawing of one side, for the screen (numbers only, no text from files)."""
        x0, y0, x1, y1 = self.bounds()
        pad = 1.0
        x0, y0, x1, y1 = x0 - pad, y0 - pad, x1 + pad, y1 + pad
        w, h = x1 - x0, y1 - y0
        fx = (lambda x: x1 - x + x0) if mirror else (lambda x: x)
        out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{x0:.3f} {-y1:.3f} {w:.3f} {h:.3f}" '
               f'width="{width_px}" height="{width_px * h / w:.0f}">',
               f'<rect x="{x0:.3f}" y="{-y1:.3f}" width="{w:.3f}" height="{h:.3f}" fill="#1d2b22"/>']
        for loop in self.loops:
            pts = " ".join(f"{fx(x):.3f},{-y:.3f}" for x, y in loop)
            out.append(f'<polygon points="{pts}" fill="#2f4a35" stroke="#e8e0c8" stroke-width="0.1"/>')
        for s in self.copper[side]:
            col = "#d8924a" if s.dark else "#2f4a35"
            for ring in s.rings:
                if len(ring) >= 3:
                    pts = " ".join(f"{fx(x):.3f},{-y:.3f}" for x, y in ring)
                    sw = f' stroke="{col}" stroke-width="{2 * s.radius:.3f}" stroke-linejoin="round"' if s.radius else ""
                    out.append(f'<polygon points="{pts}" fill="{col}" fill-rule="evenodd"{sw}/>')
                elif len(ring) == 2:
                    (ax, ay), (bx, by) = ring
                    out.append(f'<line x1="{fx(ax):.3f}" y1="{-ay:.3f}" x2="{fx(bx):.3f}" y2="{-by:.3f}" '
                               f'stroke="{col}" stroke-width="{2 * s.radius:.3f}" stroke-linecap="round"/>')
                else:
                    (ax, ay), = ring
                    out.append(f'<circle cx="{fx(ax):.3f}" cy="{-ay:.3f}" r="{s.radius:.3f}" fill="{col}"/>')
        for hole in self.holes:
            r = hole.diameter / 2
            if len(hole.points) == 1:
                (ax, ay), = hole.points
                out.append(f'<circle cx="{fx(ax):.3f}" cy="{-ay:.3f}" r="{r:.3f}" fill="#111"/>')
            else:
                (ax, ay), (bx, by) = hole.points
                out.append(f'<line x1="{fx(ax):.3f}" y1="{-ay:.3f}" x2="{fx(bx):.3f}" y2="{-by:.3f}" '
                           f'stroke="#111" stroke-width="{2 * r:.3f}" stroke-linecap="round"/>')
        out.append("</svg>")
        return "\n".join(out)


def _corners(shape):
    r = shape.radius
    for ring in shape.rings:
        for x, y in ring:
            yield (x - r, y - r)
            yield (x + r, y + r)


def chain_loops(polylines, tol=0.02):
    """Join outline pieces end to end into closed loops. Returns (loops, pieces left open)."""
    pieces = [list(p) for p in polylines if len(p) >= 2]
    loops, open_ = [], []
    close = lambda a, b: abs(a[0] - b[0]) <= tol and abs(a[1] - b[1]) <= tol
    while pieces:
        cur = pieces.pop()
        grown = True
        while not close(cur[0], cur[-1]) and grown:
            grown = False
            for k, p in enumerate(pieces):
                if close(cur[-1], p[0]):
                    cur += p[1:]
                elif close(cur[-1], p[-1]):
                    cur += p[-2::-1]
                elif close(cur[0], p[-1]):
                    cur = p[:-1] + cur
                elif close(cur[0], p[0]):
                    cur = p[:0:-1] + cur
                else:
                    continue
                pieces.pop(k)
                grown = True
                break
        if len(cur) >= 4 and close(cur[0], cur[-1]):
            loops.append(cur[:-1])
        else:
            open_.append(cur)
    return loops, open_


# --------------------------------------------------------------------------- loading
def _unpack(files):
    out, total = [], 0
    for name, data in files:
        if name.lower().endswith(".zip"):
            try:
                zf = zipfile.ZipFile(io.BytesIO(data))
            except zipfile.BadZipFile:
                raise BoardError(f"{name} isn't a readable zip file.")
            for info in zf.infolist():
                if info.is_dir() or info.filename.startswith("__MACOSX/"):
                    continue
                total += info.file_size
                if total > MAX_UNZIPPED or len(out) >= MAX_FILES:
                    raise BoardError("The zip file is too big.")
                with zf.open(info) as f:
                    out.append((info.filename.rsplit("/", 1)[-1], f.read(MAX_UNZIPPED + 1)))
        else:
            out.append((name, data))
    if len(out) > MAX_FILES:
        raise BoardError("Too many files.")
    return out


def _gerber_role(g, name):
    func = g.function.lower()
    n = name.lower()
    if func.startswith("copper"):
        return "bottom" if ",bot" in func else ("top" if ",top" in func else None)
    if func.startswith("profile"):
        return "outline"
    if func:
        return None  # mask, silkscreen, paste...
    if re.search(r"f[._]cu|\.gtl$|top[._ -]?(copper|layer)|\.cmp$", n):
        return "top"
    if re.search(r"b[._]cu|\.gbl$|bot(tom)?[._ -]?(copper|layer)|\.sol$", n):
        return "bottom"
    if re.search(r"edge[._]cuts|\.gko$|\.gm1$|\.gml$|outline|profile|\.gm$", n):
        return "outline"
    return None


def _common_name(names):
    """'blinky-F_Cu.gbr', 'blinky.drl' -> 'blinky'."""
    stems = [n.rsplit(".", 1)[0] for n in names] or ["board"]
    prefix = stems[0]
    for s in stems[1:]:
        while not s.startswith(prefix):
            prefix = prefix[:-1]
    prefix = prefix.rstrip("-_. ") or stems[0]
    return re.sub(r"[-_.](f|b)[-_.]?cu$|[-_.]edge[-_.]cuts$|[-_.](n?pth)$", "", prefix, flags=re.I) or "board"


def load_board(files):
    """Build a Board from uploaded files: [(name, bytes), ...]."""
    from .gerber import Gerber, read_excellon  # here to keep imports light
    from .kicad import read_kicad

    files = _unpack(files)
    texts = []
    for name, data in files:
        try:
            texts.append((name, data.decode("utf-8")))
        except UnicodeDecodeError:
            texts.append((name, data.decode("latin-1")))
    kicad = [(n, t) for n, t in texts if n.lower().endswith(".kicad_pcb")]
    if kicad:
        name, text = kicad[0]
        board = read_kicad(text, name)
        board.sources = [f"{name}: KiCad board"]
        return board
    board = Board(_common_name([n for n, _ in texts]))
    for name, text in texts:
        head = text.lstrip()[:2000]
        if head.startswith("M48") or (re.search(r"^T\d+C[\d.]", head, re.M) and "%FS" not in head):
            holes, warns = read_excellon(text, name)
            board.holes += holes
            for w in warns:
                board.warn(w)
            board.sources.append(f"{name}: drill file, {len(holes)} holes")
            continue
        if "%FS" not in text[:20000] and "%MO" not in text[:20000]:
            board.sources.append(f"{name}: not used")
            continue
        g = Gerber(text, name)
        role = _gerber_role(g, name)
        for w in g.warnings:
            board.warn(w)
        if role in ("top", "bottom"):
            board.copper[role] += g.shapes
            board.sources.append(f"{name}: {role} copper")
        elif role == "outline":
            board.outline += [pts for pts, _ in g.lines]
            board.sources.append(f"{name}: board outline")
        else:
            board.sources.append(f"{name}: not used")
    if not board.copper["top"] and not board.copper["bottom"] and not board.holes and not board.outline:
        raise BoardError("No copper, drill or outline files found. Upload Gerbers and drill files "
                         "(or a .zip of them), or a KiCad .kicad_pcb file.")
    return board.finish()
