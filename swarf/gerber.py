# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Swarf contributors
"""Read Gerber (RS-274X, with X2 attributes) and Excellon drill files into Swarf shapes.

Written from the published Gerber Layer Format Specification (Ucamco) and the Excellon
format. Covers what PCB tools export in practice: standard and macro apertures (including
KiCad's rounded rectangles), tracks, arcs, regions, polarity, and net attributes.
All coordinates are returned in mm.
"""

import math
import re

from .geometry import Shape, arc_points, rect, rotate

MAX_SHAPES = 500_000


class GerberError(ValueError):
    pass


# --------------------------------------------------------------------------- expressions
def _calc(expr, params):
    """Evaluate an aperture-macro expression: numbers, $n, + - x / and brackets. No eval()."""
    if len(expr) > 200 or expr.count("(") > 20:
        raise GerberError("A macro expression is too long.")
    tokens = re.findall(r"\$\d+|\d*\.\d+|\d+|[-+x/()X]", expr.replace(" ", ""))
    if "".join(tokens) != expr.replace(" ", ""):
        raise GerberError(f"Can't read macro expression '{expr}'.")
    pos = 0

    def peek():
        return tokens[pos] if pos < len(tokens) else None

    def take():
        nonlocal pos
        pos += 1
        return tokens[pos - 1]

    def atom():
        t = take()
        if t == "(":
            v = add()
            take()
            return v
        if t == "-":
            return -atom()
        if t == "+":
            return atom()
        if t.startswith("$"):
            return params.get(int(t[1:]), 0.0)
        return float(t)

    def mul():
        v = atom()
        while peek() in ("x", "X", "/"):
            op = take()
            w = atom()
            v = v * w if op in "xX" else (v / w if w else 0.0)
        return v

    def add():
        v = mul()
        while peek() in ("+", "-"):
            op = take()
            w = mul()
            v = v + w if op == "+" else v - w
        return v

    return add()


# --------------------------------------------------------------------------- Gerber
class Gerber:
    def __init__(self, text, name=""):
        self.name = name
        self.shapes = []         # copper (or other) features, in drawing order
        self.lines = []          # centre lines of every draw, for outline layers: [(pts, width)]
        self.function = ""       # X2 file function, e.g. "Copper,L1,Top"
        self.warnings = []
        self._unit = 1.0
        self._fmt = (4, 6)
        self._apertures = {}
        self._macros = {}
        self._aperture = None
        self._x = self._y = 0.0
        self._mode = 1          # 1 linear, 2 CW, 3 CCW
        self._dark = True
        self._region = None     # list of contours while in G36
        self._net = None
        self._parse(text)

    def _num(self, s):
        if s is None:
            return None
        if "." in s:
            return float(s) * self._unit
        ints, decs = self._fmt
        neg = s.startswith("-")
        s = s.lstrip("+-")
        v = int(s) / (10 ** decs) if s else 0.0
        return (-v if neg else v) * self._unit

    def _parse(self, text):
        # Extended commands live between % signs; everything else is word commands ending in *.
        for m in re.finditer(r"%([^%]*)%|([^%*]*)\*", text):
            if m.group(1) is not None:
                for block in m.group(1).split("*"):
                    block = block.strip()
                    if block:
                        self._extended(block, m.group(1))
            else:
                word = m.group(2).strip()
                if word:
                    self._word(word)
            if len(self.shapes) > MAX_SHAPES:
                raise GerberError("This Gerber file has too many features.")

    def _extended(self, block, whole):
        code = block[:2]
        if code == "FS":
            m = re.search(r"X(\d)(\d)", block)
            if m:
                self._fmt = (int(m.group(1)), int(m.group(2)))
            if "T" in block[2:4]:
                self.warnings.append(f"{self.name}: trailing-zero format isn't supported.")
        elif code == "MO":
            self._unit = 25.4 if block[2:4] == "IN" else 1.0
        elif code == "AD":
            self._define_aperture(block)
        elif code == "AM":
            self._define_macro(whole)
        elif code == "LP":
            self._dark = block[2] != "C"
        elif code == "TF":
            if block.startswith("TF.FileFunction,"):
                self.function = block[len("TF.FileFunction,"):]
        elif code == "TO":
            if block.startswith("TO.N,"):
                self._net = block[5:].split(",")[0] or None
        elif code == "TD":
            if block in ("TD", "TD.N") or block.startswith("TD.N"):
                self._net = None
        elif code in ("SR",):
            if block not in ("SR", "SRX1Y1I0J0"):
                self.warnings.append(f"{self.name}: step-and-repeat isn't supported; only one copy is used.")
        elif code in ("LM", "LR", "LS"):
            if block not in ("LMN", "LR0", "LS1"):
                self.warnings.append(f"{self.name}: mirrored, rotated or scaled objects aren't supported.")

    def _define_macro(self, whole):
        parts = [p.strip() for p in whole.split("*")]
        name = parts[0][2:]
        prims = [re.sub(r"\s+", "", p) for p in parts[1:] if p and not p.startswith("0 ") and p != "0"]
        self._macros[name] = [p for p in prims if p]

    def _define_aperture(self, block):
        m = re.match(r"ADD(\d+)([^,]+),?(.*)", block)
        if not m:
            return
        num, kind, args = int(m.group(1)), m.group(2), m.group(3)
        vals = [float(v) * self._unit for v in args.split("X") if v.strip()] if kind in "CROP" else []
        if kind in ("C", "R", "O", "P"):
            self._apertures[num] = (kind, vals)
        elif kind in self._macros:
            raw = [float(v) for v in args.split("X") if v.strip()]
            self._apertures[num] = ("M", (kind, raw))
        else:
            self.warnings.append(f"{self.name}: unknown aperture {kind}.")

    def _word(self, word):
        if word.startswith(("G04", "G4 ")):
            return  # comment
        for g in re.findall(r"G0*(\d+)", word.split("X")[0].split("Y")[0].split("D")[0]):
            g = int(g)
            if g in (1, 2, 3):
                self._mode = g
            elif g == 36:
                self._region = [[]]
            elif g == 37:
                self._end_region()
            elif g == 74:
                self.warnings.append(f"{self.name}: single-quadrant arcs (G74) are read as multi-quadrant.")
        m = re.search(r"D0*(\d+)$", word)
        d = int(m.group(1)) if m else None
        if d is not None and d >= 10:
            self._aperture = self._apertures.get(d)
            if self._aperture is None:
                self.warnings.append(f"{self.name}: aperture D{d} used but not defined.")
            return
        coords = dict(re.findall(r"([XYIJ])([-+]?[\d.]+)", word))
        if not coords and d is None:
            return
        x = self._num(coords["X"]) if "X" in coords else self._x
        y = self._num(coords["Y"]) if "Y" in coords else self._y
        i = self._num(coords.get("I")) or 0.0
        j = self._num(coords.get("J")) or 0.0
        if d is None:
            d = 1 if coords else None  # deprecated: coordinates alone repeat D01
        if d == 1:
            self._draw(x, y, i, j)
        elif d == 2:
            if self._region is not None:
                if len(self._region[-1]) > 1:
                    self._region.append([])
                else:
                    self._region[-1] = []
                self._region[-1].append((x, y))
        elif d == 3:
            self._flash(x, y)
        self._x, self._y = x, y

    def _path(self, x, y, i, j):
        if self._mode == 1:
            return [(self._x, self._y), (x, y)]
        cx, cy = self._x + i, self._y + j
        r = math.hypot(self._x - cx, self._y - cy)
        a0 = math.atan2(self._y - cy, self._x - cx)
        a1 = math.atan2(y - cy, x - cx)
        if self._mode == 3:  # CCW
            sweep = (a1 - a0) % (2 * math.pi) or 2 * math.pi
        else:
            sweep = -((a0 - a1) % (2 * math.pi) or 2 * math.pi)
        pts = arc_points(cx, cy, r, a0, sweep)
        pts[0], pts[-1] = (self._x, self._y), (x, y)
        return pts

    def _draw(self, x, y, i, j):
        pts = self._path(x, y, i, j)
        if self._region is not None:
            if not self._region[-1]:
                self._region[-1].append((self._x, self._y))
            self._region[-1].extend(pts[1:])
            return
        ap = self._aperture
        if ap is None:
            return
        kind, vals = ap
        width = vals[0] if kind == "C" and vals else (min(vals[:2]) if kind in "RO" and len(vals) >= 2 else 0.0)
        if kind not in "CRO":
            self.warnings.append(f"{self.name}: drawing with a macro aperture is read as a thin line.")
        elif kind != "C":
            self.warnings.append(f"{self.name}: drawing with a rectangular aperture is read as round.")
        self.lines.append((pts, width))
        for k in range(1, len(pts)):
            self.shapes.append(Shape([[pts[k - 1], pts[k]]], width / 2, self._dark, self._net, "track"))

    def _end_region(self):
        rings = [r for r in (self._region or []) if len(r) >= 3]
        if rings:
            self.shapes.append(Shape(rings, 0.0, self._dark, self._net, "region"))
        self._region = None

    def _flash(self, x, y):
        ap = self._aperture
        if ap is None:
            return
        kind, vals = ap
        kw = {"dark": self._dark, "net": self._net, "kind": "pad"}
        if kind == "C":
            self.shapes.append(Shape([[(x, y)]], vals[0] / 2, **kw))
        elif kind == "R":
            self.shapes.append(rect(x, y, vals[0], vals[1], **kw))
        elif kind == "O":
            self.shapes.append(rect(x, y, vals[0], vals[1], corner=min(vals[0], vals[1]) / 2, **kw))
        elif kind == "P":
            n, rot = int(vals[1] / self._unit), (vals[2] / self._unit if len(vals) > 2 else 0.0)
            pts = [rotate((vals[0] / 2, 0), rot + 360 * k / n, (x, y)) for k in range(n)]
            self.shapes.append(Shape([pts], 0.0, **kw))
        elif kind == "M":
            name, raw = vals
            for s in self._macro_shapes(name, raw, x, y):
                self.shapes.append(s)

    def _macro_shapes(self, name, raw, x, y):
        params = {k + 1: v for k, v in enumerate(raw)}
        u = self._unit
        kw = {"dark": self._dark, "net": self._net, "kind": "pad"}
        out = []
        for prim in self._macros.get(name, []):
            if prim.startswith("$") and "=" in prim:
                var, expr = prim.split("=", 1)
                params[int(var[1:])] = _calc(expr, params)
                continue
            try:
                a = [_calc(v, params) for v in prim.split(",")]
            except GerberError as e:
                self.warnings.append(f"{self.name}: {e}")
                continue
            code = int(a[0])
            if code != 7 and len(a) > 1 and a[1] == 0:
                continue  # exposure off: rare, not supported
            if code == 1:      # circle: exposure, diameter, x, y[, rotation]
                c = rotate((a[3] * u, a[4] * u), a[5] if len(a) > 5 else 0.0)
                out.append(Shape([[(x + c[0], y + c[1])]], a[2] * u / 2, **kw))
            elif code == 20:   # vector line: exposure, width, x1, y1, x2, y2, rotation
                p1 = rotate((a[3] * u, a[4] * u), a[7])
                p2 = rotate((a[5] * u, a[6] * u), a[7])
                w = a[2] * u
                dx, dy = p2[0] - p1[0], p2[1] - p1[1]
                length = math.hypot(dx, dy) or 1e-9
                nx, ny = -dy / length * w / 2, dx / length * w / 2
                pts = [(p1[0] + nx, p1[1] + ny), (p2[0] + nx, p2[1] + ny), (p2[0] - nx, p2[1] - ny),
                       (p1[0] - nx, p1[1] - ny)]
                out.append(Shape([[(x + px, y + py) for px, py in pts]], 0.0, **kw))
            elif code == 21:   # centre line: exposure, width, height, cx, cy, rotation
                w, h = a[2] * u, a[3] * u
                c = (a[4] * u, a[5] * u)
                pts = [rotate((c[0] + sx * w / 2, c[1] + sy * h / 2), a[6])
                       for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
                out.append(Shape([[(x + px, y + py) for px, py in pts]], 0.0, **kw))
            elif code == 4:    # outline: exposure, n, x0, y0, ..., rotation
                n = int(a[2])
                coords = a[3:3 + 2 * (n + 1)]
                rot = a[3 + 2 * (n + 1)] if len(a) > 3 + 2 * (n + 1) else 0.0
                pts = [rotate((coords[k] * u, coords[k + 1] * u), rot) for k in range(0, len(coords) - 2, 2)]
                out.append(Shape([[(x + px, y + py) for px, py in pts]], 0.0, **kw))
            elif code == 5:    # polygon: exposure, vertices, cx, cy, diameter, rotation
                n = int(a[2])
                pts = [rotate((a[3] * u + a[5] * u / 2 * math.cos(2 * math.pi * k / n),
                               a[4] * u + a[5] * u / 2 * math.sin(2 * math.pi * k / n)), a[6])
                       for k in range(n)]
                out.append(Shape([[(x + px, y + py) for px, py in pts]], 0.0, **kw))
            elif code == 7:    # thermal: read as a solid ring's outer disk (conservative)
                c = rotate((a[1] * u, a[2] * u), a[6] if len(a) > 6 else 0.0)
                out.append(Shape([[(x + c[0], y + c[1])]], a[3] * u / 2, **kw))
                self.warnings.append(f"{self.name}: thermal pads are read as solid.")
            else:
                self.warnings.append(f"{self.name}: macro primitive {code} isn't supported.")
        return out


# --------------------------------------------------------------------------- Excellon
class Hole:
    __slots__ = ("points", "diameter", "plated", "via")

    def __init__(self, points, diameter, plated=True, via=False):
        self.points = points  # one point for a hole, two for a slot
        self.diameter = diameter
        self.plated = plated
        self.via = via


def read_excellon(text, name=""):
    """Returns (holes, warnings)."""
    holes, warnings = [], []
    tools, tool_attr = {}, {}
    unit, decimals = 25.4, 4    # inch by default (2.4)
    zeros = "L"                 # LZ: leading zeros present, trailing suppressed
    plated = "NPTH" not in name.upper()
    pending_attr = ""
    cur = None
    x = y = 0.0
    route = None

    def num(s):
        if "." in s:
            return float(s) * unit
        neg = s.startswith("-")
        s = s.lstrip("+-")
        if zeros == "T":   # trailing zeros present, leading suppressed: digits count from the right
            v = int(s) / 10 ** decimals
        else:              # leading zeros present: pad on the right
            total = (2 if unit != 1.0 else 3) + decimals
            v = int(s.ljust(total, "0")) / 10 ** decimals
        return (-v if neg else v) * unit

    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith(";"):
            m = re.search(r"TF\.FileFunction,(\w+)", line)
            if m:
                plated = m.group(1).upper() != "NONPLATED"
            m = re.search(r"TA\.AperFunction,([^\s]+)", line)
            if m:
                pending_attr = m.group(1)
            continue
        up = line.upper()
        if up.startswith(("METRIC", "INCH")):
            unit = 1.0 if up.startswith("METRIC") else 25.4
            decimals = 3 if unit == 1.0 else 4
            if ",TZ" in up:
                zeros = "T"   # trailing zeros kept, leading dropped: count digits from the right
            if ",LZ" in up:
                zeros = "L"   # leading zeros kept, trailing dropped: pad on the right
            m = re.search(r",(0+)\.(0+)", up)
            if m:
                decimals = len(m.group(2))
            continue
        if up.startswith("M71"):
            unit = 1.0
            continue
        if up.startswith("M72"):
            unit = 25.4
            continue
        m = re.match(r"T(\d+)C([\d.]+)", up)
        if m:
            tools[int(m.group(1))] = float(m.group(2)) * unit
            tool_attr[int(m.group(1))] = pending_attr
            pending_attr = ""
            continue
        m = re.match(r"T(\d+)$", up)
        if m:
            cur = int(m.group(1))
            continue
        if up.startswith("M15"):
            route = [(x, y)]
            continue
        if up.startswith(("M16", "M17")):
            if route and len(route) >= 2 and cur in tools:
                for k in range(1, len(route)):
                    holes.append(Hole([route[k - 1], route[k]], tools[cur], plated))
            route = None
            continue
        coords = dict(re.findall(r"([XY])([-+]?[\d.]+)", up.split("G85")[0]))
        if not coords or cur is None:
            continue
        x = num(coords["X"]) if "X" in coords else x
        y = num(coords["Y"]) if "Y" in coords else y
        if up.startswith("G00"):
            continue  # routing: move without cutting
        if route is not None:
            route.append((x, y))
            continue
        d = tools.get(cur)
        if d is None:
            warnings.append(f"{name}: tool T{cur} has no size.")
            continue
        via = "via" in tool_attr.get(cur, "").lower()
        if "G85" in up:
            end = dict(re.findall(r"([XY])([-+]?[\d.]+)", up.split("G85")[1]))
            x2 = num(end["X"]) if "X" in end else x
            y2 = num(end["Y"]) if "Y" in end else y
            holes.append(Hole([(x, y), (x2, y2)], d, plated, via))
            x, y = x2, y2
        else:
            holes.append(Hole([(x, y)], d, plated, via))
    return holes, warnings
