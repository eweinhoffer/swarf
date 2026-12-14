# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Swarf contributors
"""Turn a board into G-code jobs: isolation around copper, holes, then the outline.

- Traces: the tool runs around each copper area at a distance of its own radius (plus more
  passes, each a stepover further out, for wider clearance). Copper stays where it is not
  needed electrically, as in most PCB milling.
- Holes: a hole up to a little wider than the tool is plunged; bigger holes and slots are
  cut around their edge, stepping down.
- Outline: cut outside the board edge (and inside cut-outs), stepping down through the
  material.
One job per tool, so tool changes happen between jobs. Z zero is the top of the copper.
Jobs are placed so the board's lower-left corner sits at (margin, margin) from the work origin.
"""

import math

from . import geometry as geo
from .tools import DEFAULT_TOOLS

DEFAULTS = {
    "side": "top",              # which copper to mill; "bottom" mirrors the board left-right
    "trace_tool": "flat-1/64",
    "cut_tool": "flat-1/32",    # holes and outline
    "trace_depth": 0.1,         # mm into the copper
    "clearance": 0.0,           # mm of copper to clear around features (0 = one pass)
    "thickness": 1.6,           # material thickness (mm)
    "cut_extra": 0.05,          # how far below the material the outline and holes go
    "margin": 2.0,              # mm from the work origin to the board's lower-left corner
    "traces": True, "holes": True, "outline": True,
    "vias": False,              # vias usually aren't drilled on a single-sided mill job
    "safe_z": 2.0, "end_z": 5.0,
    "resolution": 0.02,         # mm: grid used for isolation (accuracy about half of this)
}


MAX_BOARD_MM = 300.0


class CamError(ValueError):
    pass


def tool_width(tool, depth):
    """Cutting width at a depth: V-bits get wider the deeper they go."""
    if "angle" in tool:
        return tool["diameter"] + 2 * depth * math.tan(math.radians(tool["angle"] / 2))
    return tool["diameter"]


def make_jobs(board, options=None, tools=None):
    """Returns {"jobs": [{name, tool, gcode, ...}], "warnings": [...], "stats": {...}}.

    `tools` is the tool library (a list of tool dicts); feeds and speeds come from it.
    """
    opt = dict(DEFAULTS)
    opt.update({k: v for k, v in (options or {}).items() if k in DEFAULTS})
    library = {t["id"]: t for t in (tools or DEFAULT_TOOLS)}
    for key in ("trace_tool", "cut_tool"):
        if opt[key] not in library:
            raise CamError(f"The tool '{opt[key]}' isn't in the tool library.")
    for key in ("traces", "holes", "outline", "vias"):
        opt[key] = bool(opt[key])
    if opt["side"] not in ("top", "bottom"):
        raise CamError("Side must be top or bottom.")
    for key, lo, hi in (("trace_depth", 0.01, 1.0), ("thickness", 0.2, 10.0), ("cut_extra", 0.0, 0.5),
                        ("clearance", 0.0, 5.0), ("margin", 0.0, 50.0),
                        ("resolution", 0.005, 0.1)):
        v = float(opt[key])
        if not lo <= v <= hi:
            raise CamError(f"{key.replace('_', ' ')} must be between {lo} and {hi}.")
        opt[key] = v

    warnings = list(board.warnings)
    bx0, by0, bx1, by1 = board.bounds()
    mirror = opt["side"] == "bottom"

    def place(x, y):
        x = (bx1 - x) if mirror else (x - bx0)
        return x + opt["margin"], y - by0 + opt["margin"]

    copper = [s.transformed(place) for s in board.copper[opt["side"]]]
    loops = [[place(x, y) for x, y in loop] for loop in board.loops]
    holes = [(h, [place(*p) for p in h.points]) for h in board.holes]
    other = "bottom" if opt["side"] == "top" else "top"
    if board.copper[other] and opt["traces"]:
        warnings.append(f"The board also has {other} copper. This job mills the {opt['side']} side "
                        f"only; connections on the {other} side will need wires.")
    W, H = bx1 - bx0 + 2 * opt["margin"], by1 - by0 + 2 * opt["margin"]
    if max(bx1 - bx0, by1 - by0) > MAX_BOARD_MM:
        raise CamError(f"The board is {bx1 - bx0:.0f} x {by1 - by0:.0f} mm, bigger than any desktop mill. "
                       "Check the file's units.")

    jobs, stats = [], {}
    trace_tool, cut_tool = library[opt["trace_tool"]], library[opt["cut_tool"]]
    trace_paths, cut_ops = [], []

    if opt["traces"] and copper:
        trace_paths, info = isolation(copper, loops, trace_tool, opt, (0, 0, W, H))
        warnings += info["warnings"]
        if info["narrow_gaps"]:
            fits = suggest_tool(copper, trace_tool, library.values(), opt, (0, 0, W, H))
            if fits:
                warnings.append(f"The {fits['name']} in your tool library fits everywhere.")
                stats["suggested_tool"] = fits["id"]
        stats["traces"] = info
    if opt["holes"]:
        cut_ops += hole_ops(holes, cut_tool, opt, warnings)
    if opt["outline"]:
        if loops:
            cut_ops += outline_ops(loops, cut_tool, opt, warnings)
        else:
            warnings.append("No board outline, so the board won't be cut out.")

    name = board.name.rsplit(".", 1)[0] if board.name else "board"
    if trace_paths:
        jobs.append(_job(f"{name} 1 traces", trace_tool, opt,
                         [("trace", p, opt["trace_depth"]) for p in trace_paths]))
    if cut_ops:
        label = "holes and outline" if opt["holes"] and opt["outline"] and loops else (
            "holes" if opt["holes"] else "outline")
        if opt["cut_tool"] == opt["trace_tool"] and jobs:
            jobs[0]["ops"] += cut_ops
            jobs[0] = _job(f"{name} traces, {label}", trace_tool, opt, jobs[0]["ops"])
        else:
            jobs.append(_job(f"{name} {len(jobs) + 1} {label}", cut_tool, opt, cut_ops))
    if not jobs:
        raise CamError("Nothing to cut: turn on traces, holes or outline.")
    for job in jobs:
        job["gcode"] = _gcode(job, opt)
        del job["ops"]
    return {"jobs": jobs, "warnings": warnings, "stats": stats,
            "size": [round(W, 2), round(H, 2)]}


# --------------------------------------------------------------------------- isolation
def isolation(copper, loops, tool, opt, area):
    res = opt["resolution"]
    width = tool_width(tool, opt["trace_depth"])
    r = width / 2
    step = width * tool["stepover"]
    passes = 1 + max(0, math.ceil((opt["clearance"] - width) / step - 1e-9))
    if passes > 20:
        raise CamError("That clearance needs more than 20 passes. Use a bigger tool or less clearance.")
    reach = r + step * (passes - 1)
    x0, y0, x1, y1 = area
    m = reach + 2 * res
    grid = lambda: geo.Raster(x0 - m, y0 - m, x1 + m, y1 + m, res)
    warnings = []

    tight = narrow_gaps(copper, r, grid())
    if tight:
        where = "; ".join(f"({x:.1f}, {y:.1f})" for x, y in tight[:6])
        warnings.append(f"The {tool['name']} ({width:.2f} mm cut) is too wide to fit between copper in "
                        f"{len(tight)} place{'s' if len(tight) != 1 else ''}, near {where} mm. Those "
                        f"spots won't be isolated. Try a smaller tool.")

    board_area = None
    if loops:
        board_area = grid().draw([geo.Shape(loops, r)])  # keep cuts on the board (plus a tool radius)

    paths = []
    for k in range(passes):
        d = r + k * step
        raster = grid().draw([s.grown(d) for s in copper])
        for loop in raster.contours():
            loop = geo.simplify(loop, res * 0.75)
            if len(loop) < 3:
                continue
            paths += _clip(loop, board_area)
    paths = _order(paths)
    length = sum(geo.path_length(p) for p in paths)
    return paths, {"warnings": warnings, "paths": len(paths), "length_mm": round(length), "passes": passes,
                   "tool_width": round(width, 3), "narrow_gaps": len(tight)}


def suggest_tool(copper, current, library, opt, area, tries=3):
    """The widest tool in the library that is narrower than `current` and fits every gap."""
    x0, y0, x1, y1 = area
    smaller = sorted((t for t in library if tool_width(t, opt["trace_depth"]) < tool_width(current, opt["trace_depth"])),
                     key=lambda t: -tool_width(t, opt["trace_depth"]))
    for tool in smaller[:tries]:
        r = tool_width(tool, opt["trace_depth"]) / 2
        m = r + 2 * opt["resolution"]
        grid = geo.Raster(x0 - m, y0 - m, x1 + m, y1 + m, opt["resolution"])
        if not narrow_gaps(copper, r, grid):
            return tool
    return None


def narrow_gaps(copper, r, raster):
    """Places where copper areas that aren't connected are closer than the tool's width."""
    raw = raster.like().draw(copper)
    labels, _ = raw.components()
    # Areas on the same net may run together; others must stay apart.
    tag_of = {}
    for s in copper:
        x, y = s.rings[0][0]
        lab = raw.label_at(labels, x, y)
        if lab is not None and s.net and lab not in tag_of:
            tag_of[lab] = s.net
    rows = [[] for _ in range(raster.nrows)]
    grow = max(r - raster.res, 0.0)
    for s in copper:
        x, y = s.rings[0][0]
        lab = raw.label_at(labels, x, y)
        tag = tag_of.get(lab, lab) if lab is not None else id(s)
        for j, a, b in raster.shape_spans(s.grown(grow)):
            rows[j].append((a, b, tag))
    hits = {}
    for j, row in enumerate(rows):
        if len(row) < 2:
            continue
        row.sort(key=lambda t: (t[0], t[1]))
        best_end, best_tag, alt_end = -1, None, -1
        for a, b, tag in row:
            if tag != best_tag and a < best_end:
                hit = (a + best_end) / 2
            elif tag == best_tag and a < alt_end:
                hit = (a + alt_end) / 2
            else:
                hit = None
            if hit is not None:
                x = raster.x0 + hit * raster.res
                y = raster.y0 + (j + 0.5) * raster.res
                hits.setdefault((round(x / 1.0), round(y / 1.0)), (x, y))
            if b > best_end:
                if tag != best_tag:
                    alt_end = best_end
                best_end, best_tag = b, tag
            elif tag != best_tag and b > alt_end:
                alt_end = b
    return list(hits.values())


def _clip(loop, keep):
    """Split a closed loop into the pieces inside `keep` (None keeps everything)."""
    if keep is None:
        return [loop + [loop[0]]]
    inside = [keep.contains(x, y) for x, y in loop]
    if all(inside):
        return [loop + [loop[0]]]
    if not any(inside):
        return []
    start = inside.index(False)
    seq = loop[start:] + loop[:start] + [loop[start]]
    ins = inside[start:] + inside[:start] + [inside[start]]
    pieces, cur = [], []
    for p, ok in zip(seq, ins):
        if ok:
            cur.append(p)
        elif cur:
            if len(cur) > 1:
                pieces.append(cur)
            cur = []
    return pieces


def _order(paths, start=(0.0, 0.0)):
    """Nearest-first order. Closed loops start at their point nearest the tool."""
    left = list(paths)
    out, pos = [], start
    while left:
        best, bi, rot = math.inf, 0, 0
        for i, p in enumerate(left):
            closed = len(p) > 2 and p[0] == p[-1]
            cands = range(len(p) - 1) if closed else (0, len(p) - 1)
            for k in cands:
                d = (p[k][0] - pos[0]) ** 2 + (p[k][1] - pos[1]) ** 2
                if d < best:
                    best, bi, rot = d, i, k
        p = left.pop(bi)
        if len(p) > 2 and p[0] == p[-1]:
            p = p[rot:-1] + p[:rot] + [p[rot]]
        elif rot:
            p = p[::-1]
        out.append(p)
        pos = p[-1]
    return out


# --------------------------------------------------------------------------- holes, outline
def hole_ops(holes, tool, opt, warnings):
    d_tool = tool["diameter"]
    depth = opt["thickness"] + opt["cut_extra"]
    small, skipped, ops = 0, 0, []
    for h, pts in holes:
        if h.via and not opt["vias"]:
            skipped += 1
            continue
        if h.diameter < d_tool - 0.01:
            small += 1
        ring_r = (h.diameter - d_tool) / 2
        if ring_r <= 0.05:
            if len(pts) == 1:
                ops.append(("drill", pts[0], depth))
            else:
                ops.append(("slot", pts, depth))
        else:
            shape = geo.Shape([pts], ring_r)
            ops.append(("ring", _ring_path(shape), depth))
    if skipped:
        warnings.append(f"{skipped} vias are not drilled (turn on 'drill vias' to include them).")
    if small:
        warnings.append(f"{small} holes are smaller than the {tool['name']} and will come out "
                        f"{d_tool:.2f} mm wide.")
    centre = lambda op: op[1] if op[0] == "drill" else op[1][0]
    ordered, pos = [], (0.0, 0.0)
    while ops:  # nearest first
        i = min(range(len(ops)), key=lambda k: math.dist(centre(ops[k]), pos))
        ordered.append(ops.pop(i))
        pos = centre(ordered[-1])
    return ordered


def _ring_path(shape, tol=0.005):
    """The path around a round hole or slot (shape with 1 or 2 points), counter-clockwise."""
    pts, r = shape.rings[0], shape.radius
    if len(pts) == 1:
        (cx, cy), = pts
        loop = geo.arc_points(cx, cy, r, 0.0, 2 * math.pi, tol)
        return loop
    (x1, y1), (x2, y2) = pts
    a = math.atan2(y2 - y1, x2 - x1)
    half1 = geo.arc_points(x2, y2, r, a - math.pi / 2, math.pi, tol)
    half2 = geo.arc_points(x1, y1, r, a + math.pi / 2, math.pi, tol)
    return half1 + half2 + [half1[0]]


def outline_ops(loops, tool, opt, warnings):
    r = tool["diameter"] / 2
    res = min(opt["resolution"], 0.02)
    xs = [p[0] for loop in loops for p in loop]
    ys = [p[1] for loop in loops for p in loop]
    m = r + 4 * res
    raster = geo.Raster(min(xs) - m, min(ys) - m, max(xs) + m, max(ys) + m, res)
    raster.draw([geo.Shape(loops, r)])
    paths = [geo.simplify(c, res * 0.5) for c in raster.contours()]
    paths = [p + [p[0]] for p in paths if len(p) >= 3]
    if len(paths) < len(loops):
        warnings.append("A cut-out in the board is too small for the outline tool and is skipped.")
    # inner cut-outs first, the outside edge last so the board stays held until the end
    paths.sort(key=lambda p: abs(geo.polygon_area(p[:-1])))
    return [("outline", p, opt["thickness"] + opt["cut_extra"]) for p in paths]


# --------------------------------------------------------------------------- G-code
def _job(name, tool, opt, ops):
    return {"name": name, "tool": tool["name"], "tool_id": tool["id"], "tool_diameter": tool["diameter"],
            "ops": ops, "rpm": tool["rpm"], "feed": tool["feed"], "plunge": tool["plunge"],
            "_tool": tool}


def _f(v):
    s = f"{v:.3f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def _gcode(job, opt):
    tool = job.pop("_tool")
    safe, feed, plunge = opt["safe_z"], tool["feed"], tool["plunge"]
    lines = [f"(Swarf PCB job: {_ascii(job['name'])})",
             f"(Tool: {_ascii(tool['name'])}, {tool['diameter']:.3f} mm, {tool['rpm']} rpm, "
             f"feed {tool['feed']:g}, plunge {tool['plunge']:g} mm/min)",
             "(Z zero is the top of the copper. Origin is the material's lower-left corner.)",
             "G21 G90 G94 G17",
             f"G0 Z{_f(opt['end_z'])}",
             f"M3 S{tool['rpm']}",
             "G4 P3"]
    at_safe = False

    def go(p):
        nonlocal at_safe
        if not at_safe:
            lines.append(f"G0 Z{_f(safe)}")
            at_safe = True
        lines.append(f"G0 X{_f(p[0])} Y{_f(p[1])}")

    def down(z):
        nonlocal at_safe
        lines.append(f"G1 Z{_f(-z)} F{plunge}")
        at_safe = False

    def cut(pts):
        first = True
        for x, y in pts:
            lines.append(f"G1 X{_f(x)} Y{_f(y)}" + (f" F{feed}" if first else ""))
            first = False

    for kind, data, depth in job["ops"]:
        steps = _depths(depth, tool["pass_depth"]) if kind != "trace" else [depth]
        if kind == "drill":
            go(data)
            for z in steps:          # peck: down, back up to clear chips
                down(z)
                lines.append(f"G0 Z{_f(0.5)}")
            lines.append(f"G0 Z{_f(safe)}")
            at_safe = True
        elif kind == "slot":
            go(data[0])
            for z in steps:
                down(z)
                cut([data[1], data[0]])
            lines.append(f"G0 Z{_f(safe)}")
            at_safe = True
        else:  # trace, ring, outline: follow the path at each depth
            go(data[0])
            closed = data[0] == data[-1]
            for i, z in enumerate(steps):
                if i and not closed:
                    lines.append(f"G0 Z{_f(safe)}")
                    lines.append(f"G0 X{_f(data[0][0])} Y{_f(data[0][1])}")
                down(z)
                cut(data[1:])
            lines.append(f"G0 Z{_f(safe)}")
            at_safe = True
    lines += [f"G0 Z{_f(opt['end_z'])}", "M5", "M30"]
    return "\n".join(lines) + "\n"


def _depths(total, per_pass):
    n = max(1, int(math.ceil(total / per_pass - 1e-9)))
    return [total * (k + 1) / n for k in range(n)]


def _ascii(s):
    return "".join(c for c in s if 32 <= ord(c) < 127 and c not in "()%!~;")
