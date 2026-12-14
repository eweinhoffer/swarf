# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Swarf contributors
"""Read a KiCad board file (.kicad_pcb, KiCad 6 and later) into Swarf's board model.

Reads copper (pads, tracks, arcs, vias, filled zones, copper graphics), the Edge.Cuts
outline, and drilled holes. KiCad's Y axis points down; Swarf flips it so Y points up,
like Gerber files and the machine.
"""

import math
import re

from .board import Board
from .gerber import Hole
from .geometry import Shape, arc_through, rect, rotate, track

TOKEN = re.compile(r'\(|\)|"(?:[^"\\]|\\.)*"|[^\s()"]+')
MAX_DEPTH = 200


class KicadError(ValueError):
    pass


def parse_sexpr(text):
    stack, cur = [], []
    for m in TOKEN.finditer(text):
        t = m.group()
        if t == "(":
            stack.append(cur)
            if len(stack) > MAX_DEPTH:
                raise KicadError("The file is nested too deeply.")
            cur = []
        elif t == ")":
            if not stack:
                raise KicadError("Unbalanced brackets.")
            done, cur = cur, stack.pop()
            cur.append(done)
        elif t.startswith('"'):
            cur.append(Str(t[1:-1].replace('\\"', '"').replace("\\\\", "\\")))
        else:
            cur.append(t)
    if stack or len(cur) != 1:
        raise KicadError("This isn't a complete KiCad file.")
    return cur[0]


class Str(str):
    """A quoted string, so it isn't mistaken for a keyword."""


def find(node, key):
    for item in node[1:]:
        if isinstance(item, list) and item and item[0] == key:
            return item
    return None


def find_all(node, key):
    return [i for i in node[1:] if isinstance(i, list) and i and i[0] == key]


def nums(node, n=None):
    vals = [float(v) for v in node[1:] if not isinstance(v, list) and _is_num(v)]
    return vals if n is None else (vals + [0.0] * n)[:n]


def _is_num(v):
    try:
        float(v)
        return not isinstance(v, Str)
    except ValueError:
        return False


def layers_of(node):
    lay = find(node, "layer") or find(node, "layers")
    return [str(v) for v in lay[1:] if not isinstance(v, list)] if lay else []


def copper_sides(layers):
    sides = set()
    for name in layers:
        if name in ("F.Cu", "*.Cu", "F&B.Cu"):
            sides.add("top")
        if name in ("B.Cu", "*.Cu", "F&B.Cu"):
            sides.add("bottom")
    return sides


def read_kicad(text, name="board.kicad_pcb"):
    root = parse_sexpr(text)
    if not root or root[0] != "kicad_pcb":
        raise KicadError("This isn't a KiCad board file.")
    board = Board(name)
    netnames = {}
    for n in find_all(root, "net"):
        if len(n) >= 3:
            netnames[str(n[1])] = str(n[2])

    def net_of(node):
        n = find(node, "net")
        if not n or len(n) < 2:
            return None
        key = n[-1] if isinstance(n[-1], Str) else netnames.get(str(n[1]))
        return str(key) if key else None

    flip = lambda x, y: (x, -y)
    add = board.add_copper

    for item in root[1:]:
        if not isinstance(item, list) or not item:
            continue
        kind = item[0]
        if kind == "segment":
            (x1, y1), (x2, y2) = nums(find(item, "start"), 2), nums(find(item, "end"), 2)
            w = nums(find(item, "width"), 1)[0]
            for side in copper_sides(layers_of(item)):
                add(side, track(*flip(x1, y1), *flip(x2, y2), w, net=net_of(item), kind="track"))
        elif kind == "arc":
            pts = [flip(*nums(find(item, k), 2)) for k in ("start", "mid", "end")]
            w = nums(find(item, "width"), 1)[0]
            line = arc_through(*pts)
            for side in copper_sides(layers_of(item)):
                for k in range(1, len(line)):
                    add(side, Shape([[line[k - 1], line[k]]], w / 2, net=net_of(item), kind="track"))
        elif kind == "via":
            x, y = nums(find(item, "at"), 2)
            size = nums(find(item, "size"), 1)[0]
            drill = nums(find(item, "drill"), 1)[0]
            sides = copper_sides(layers_of(item)) or {"top", "bottom"}
            for side in sides:
                add(side, Shape([[flip(x, y)]], size / 2, net=net_of(item), kind="via"))
            board.holes.append(Hole([flip(x, y)], drill, True, True))
        elif kind == "zone":
            net = net_of(item)
            for fp in find_all(item, "filled_polygon"):
                ring = _pts(find(fp, "pts"), flip)
                for side in copper_sides(layers_of(fp)):
                    if len(ring) >= 3:
                        add(side, Shape([ring], 0.0, net=net, kind="zone"))
        elif kind == "footprint" or kind == "module":
            _footprint(board, item, flip, net_of)
        elif kind.startswith("gr_"):
            _graphic(board, item, flip, None)
    board.finish()
    return board


def _pts(node, transform):
    out = []
    if not node:
        return out
    for p in node[1:]:
        if isinstance(p, list) and p[0] == "xy":
            out.append(transform(*nums(p, 2)))
        elif isinstance(p, list) and p[0] == "arc":
            arc = arc_through(*[transform(*nums(find(p, k), 2)) for k in ("start", "mid", "end")])
            out.extend(arc if not out or out[-1] != arc[0] else arc[1:])
    return out


def _graphic(board, item, transform, net):
    """gr_* / fp_* drawings: copper ones become copper; Edge.Cuts ones become the outline."""
    layers = layers_of(item)
    sides = copper_sides(layers)
    edge = "Edge.Cuts" in layers
    if not sides and not edge:
        return
    kind = item[0][3:]
    stroke = find(item, "stroke")
    w = nums(find(stroke, "width"), 1)[0] if stroke and find(stroke, "width") else (
        nums(find(item, "width"), 1)[0] if find(item, "width") else 0.0)
    fill = find(item, "fill")
    filled = bool(fill) and str(fill[1]) in ("yes", "solid")
    paths, closed = [], False
    if kind == "line":
        paths = [[transform(*nums(find(item, "start"), 2)), transform(*nums(find(item, "end"), 2))]]
    elif kind == "arc":
        if find(item, "mid"):
            paths = [arc_through(*[transform(*nums(find(item, k), 2)) for k in ("start", "mid", "end")])]
        else:  # KiCad 6 style: start = centre, end = start point, angle
            cx, cy = nums(find(item, "start"), 2)
            sx, sy = nums(find(item, "end"), 2)
            ang = nums(find(item, "angle"), 1)[0]
            r = math.hypot(sx - cx, sy - cy)
            a0 = math.atan2(sy - cy, sx - cx)
            pts = [(cx + r * math.cos(a0 + math.radians(ang) * k / 32),
                    cy + r * math.sin(a0 + math.radians(ang) * k / 32)) for k in range(33)]
            paths = [[transform(*p) for p in pts]]
    elif kind == "circle":
        cx, cy = nums(find(item, "center"), 2)
        ex, ey = nums(find(item, "end"), 2)
        r = math.hypot(ex - cx, ey - cy)
        c = transform(cx, cy)
        n = max(16, int(2 * math.pi * r / 0.05))
        paths = [[(c[0] + r * math.cos(2 * math.pi * k / n), c[1] + r * math.sin(2 * math.pi * k / n))
                  for k in range(n)]]
        closed = True
    elif kind == "rect":
        (x1, y1), (x2, y2) = nums(find(item, "start"), 2), nums(find(item, "end"), 2)
        paths = [[transform(x1, y1), transform(x2, y1), transform(x2, y2), transform(x1, y2)]]
        closed = True
    elif kind == "poly":
        paths = [_pts(find(item, "pts"), transform)]
        closed = True
    else:
        if kind == "text" and sides:
            board.warn("Text on copper isn't milled yet.")
        return
    for path in paths:
        if len(path) < 2:
            continue
        if edge:
            board.outline.append(path + [path[0]] if closed else path)
        for side in sides:
            if closed and filled:
                board.add_copper(side, Shape([path], w / 2, net=net, kind="graphic"))
            else:
                loop = path + [path[0]] if closed else path
                for k in range(1, len(loop)):
                    board.add_copper(side, Shape([[loop[k - 1], loop[k]]], w / 2, net=net, kind="graphic"))


def _footprint(board, fp, flip, net_of):
    at = nums(find(fp, "at"), 3)
    fx, fy, frot = at

    def to_board(px, py):
        # KiCad: Y down, positive angles turn counter-clockwise on screen.
        a = math.radians(frot)
        x = fx + px * math.cos(a) + py * math.sin(a)
        y = fy - px * math.sin(a) + py * math.cos(a)
        return flip(x, y)

    for g in fp[1:]:
        if isinstance(g, list) and g and str(g[0]).startswith("fp_"):
            _graphic(board, g, to_board, None)
    for pad in find_all(fp, "pad"):
        _pad(board, pad, to_board, flip, net_of, frot)


def _pad(board, pad, to_board, flip, net_of, frot):
    ptype, pshape = str(pad[2]), str(pad[3])
    px, py, prot = nums(find(pad, "at"), 3)
    cx, cy = to_board(px, py)
    w, h = nums(find(pad, "size"), 2)
    # KiCad saves a pad's angle including the footprint's; Y is flipped, so angles turn the
    # other way in Swarf's coordinates.
    angle = -prot
    net = net_of(pad)
    sides = copper_sides(layers_of(pad))
    shapes = []
    kw = {"net": net, "kind": "pad"}
    if pshape == "circle":
        shapes = [Shape([[(cx, cy)]], w / 2, **kw)]
    elif pshape in ("rect", "trapezoid"):
        shapes = [rect(cx, cy, w, h, angle, **kw)]
    elif pshape == "oval":
        shapes = [rect(cx, cy, w, h, angle, corner=min(w, h) / 2, **kw)]
    elif pshape == "roundrect":
        ratio = nums(find(pad, "roundrect_rratio"), 1)[0] if find(pad, "roundrect_rratio") else 0.25
        shapes = [rect(cx, cy, w, h, angle, corner=ratio * min(w, h), **kw)]
    elif pshape == "custom":
        opts = find(pad, "options")
        anchor = str(find(opts, "anchor")[1]) if opts and find(opts, "anchor") else "circle"
        shapes = [rect(cx, cy, w, h, angle, **kw)] if anchor == "rect" else [Shape([[(cx, cy)]], w / 2, **kw)]
        prims = find(pad, "primitives")
        local = lambda x, y: (lambda p: (cx + p[0], cy + p[1]))(rotate((x, -y), angle))
        sub = Board("pad")
        for g in (prims[1:] if prims else []):
            if not isinstance(g, list):
                continue
            node = list(g) + [["layer", Str("F.Cu")]]
            if str(g[0]) in ("gr_poly", "gr_circle", "gr_rect") and not find(g, "fill"):
                node.append(["fill", "yes"])  # pad primitives are filled unless they say otherwise
            _graphic(sub, node, local, net)
        for s in sub.copper["top"]:
            s.kind = "pad"
            shapes.append(s)
    else:
        board.warn(f"Pad shape '{pshape}' isn't supported.")
    for side in sides:
        for s in shapes:
            board.add_copper(side, s)
    drill = find(pad, "drill")
    if drill and ptype in ("thru_hole", "np_thru_hole"):
        vals = nums(drill)
        offset = find(drill, "offset")
        ox, oy = nums(offset, 2) if offset else (0.0, 0.0)
        hx, hy = to_board(px + ox, py + oy) if offset else (cx, cy)
        plated = ptype == "thru_hole"
        if "oval" in [str(v) for v in drill[1:]] and len(vals) >= 2 and abs(vals[0] - vals[1]) > 1e-6:
            dw, dh = vals[0], vals[1]
            d = min(dw, dh)
            half = (max(dw, dh) - d) / 2
            dx, dy = (half, 0.0) if dw > dh else (0.0, half)
            p1 = rotate((-dx, dy), angle, (hx, hy))
            p2 = rotate((dx, -dy), angle, (hx, hy))
            board.holes.append(Hole([p1, p2], d, plated))
        elif vals:
            board.holes.append(Hole([(hx, hy)], vals[0], plated))
