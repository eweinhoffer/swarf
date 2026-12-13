# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Swarf contributors
"""Check and clean a G-code file before it goes to the mill, and work out its preview.

The checks follow what g2core on the Othermill does with each code:
- "%" anywhere flushes the queue, and "!" / "~" pause and resume, wherever they appear.
- Codes the Othermill doesn't support (M4 reverse spindle, cutter and tool-length
  compensation, canned cycles) are refused rather than silently skipped.
- Jobs run in G55, the work origin Swarf sets. Files that pick another coordinate
  system, or change offsets themselves, are refused.
"""

import math
import re

MAX_LINE = 250
RAPID_MM_MIN = 2600
WORD = re.compile(r"([A-Z])\s*([-+]?(?:\d+\.?\d*|\.\d+))")
ALLOWED_G = {0, 1, 2, 3, 4, 17, 20, 21, 40, 49, 61, 64, 80, 90, 94}
REFUSED_G = {
    10: "changes stored offsets", 28: "moves to a stored position", 30: "moves to a stored position",
    41: "cutter compensation isn't supported", 42: "cutter compensation isn't supported",
    43: "tool-length offsets aren't supported", 92: "changes the origin",
    93: "inverse-time feed isn't supported", 18: "only XY-plane arcs are supported",
    19: "only XY-plane arcs are supported", 38: "probing belongs in Swarf's setup, not in a job",
    53: "machine-coordinate moves aren't allowed in jobs",
    54: "selects G54; Swarf runs jobs in G55 (the work origin you set)",
    56: "selects G56; Swarf runs jobs in G55", 57: "selects G57; Swarf runs jobs in G55",
    58: "selects G58; Swarf runs jobs in G55", 59: "selects G59; Swarf runs jobs in G55",
    91: "incremental mode isn't supported yet",
}
CANNED = set(range(73, 90)) - {80}


def strip_comments(line):
    line = re.sub(r"\([^)]*\)", "", line)
    return line.split(";", 1)[0].strip()


def check(text, max_preview_segments=200_000):
    """Return the cleaned lines plus errors, warnings, bounds, time estimate and preview."""
    errors, warnings, lines, tools = [], [], [], set()
    dropped = {"%": 0, "M6": 0, "coolant": 0}
    uses_spindle = False
    unit = 1.0                      # mm per file unit
    pos = {"X": None, "Y": None, "Z": None}
    motion, feed = 0, None
    bounds = {a: [math.inf, -math.inf] for a in "xyz"}
    segments, est_s = [], 0.0

    def grow(x, y, z):
        for a, v in zip("xyz", (x, y, z)):
            if v is not None:
                bounds[a][0] = min(bounds[a][0], v)
                bounds[a][1] = max(bounds[a][1], v)

    for n, raw in enumerate(text.splitlines(), 1):
        if any(ord(c) > 127 for c in raw):
            line_ascii = strip_comments(raw.encode("ascii", "ignore").decode())
            if line_ascii != strip_comments(raw):
                errors.append(f"Line {n}: contains non-ASCII characters outside a comment.")
                continue
            raw = raw.encode("ascii", "ignore").decode()
        line = re.sub(r"^N\d+\s*", "", strip_comments(raw.replace("\t", " ")).upper())  # Swarf adds its own line numbers
        if not line:
            continue
        if line.startswith("%"):
            dropped["%"] += 1
            continue
        if any(c in line for c in "!~%"):
            errors.append(f"Line {n}: contains '!', '~' or '%', which the mill treats as "
                          f"pause, resume or flush: {raw.strip()}")
            continue
        if len(line) > MAX_LINE:
            errors.append(f"Line {n}: longer than {MAX_LINE} characters.")
            continue
        words = WORD.findall(line)
        leftover = WORD.sub("", line).replace(" ", "")
        if leftover:
            errors.append(f"Line {n}: can't read '{leftover}' in: {raw.strip()}")
            continue
        g_codes = [float(v) for k, v in words if k == "G"]
        m_codes = [float(v) for k, v in words if k == "M"]
        vals = {k: float(v) for k, v in words if k not in "GM"}
        bad = False
        for g in g_codes:
            gi = int(g)
            if g != gi:  # this build truncates dotted codes: G59.1 would run as G59
                errors.append(f"Line {n}: G{g:g} isn't supported (dotted codes).")
                bad = True
            elif gi in REFUSED_G:
                errors.append(f"Line {n}: G{gi} {REFUSED_G[gi]}.")
                bad = True
            elif gi in CANNED:
                errors.append(f"Line {n}: G{gi} canned cycles aren't supported.")
                bad = True
            elif gi not in ALLOWED_G:
                errors.append(f"Line {n}: G{gi} isn't supported.")
                bad = True
        keep_m = []
        for m in m_codes:
            mi = int(m)
            if m != mi:
                errors.append(f"Line {n}: M{m:g} isn't supported (dotted codes).")
                bad = True
            elif mi == 3:
                uses_spindle = True
                keep_m.append(mi)
            elif mi == 4:
                errors.append(f"Line {n}: M4 (reverse spindle) isn't supported; the spindle only runs forward.")
                bad = True
            elif mi in (2, 5, 30):
                keep_m.append(mi)
            elif mi == 6:
                dropped["M6"] += 1
            elif mi in (7, 8, 9):
                dropped["coolant"] += 1
            elif mi in (0, 1):
                errors.append(f"Line {n}: M{mi} (program pause) isn't supported yet.")
                bad = True
            else:
                errors.append(f"Line {n}: M{mi} isn't supported.")
                bad = True
        if bad:
            continue
        if "T" in vals:
            tools.add(int(vals["T"]))
        if "S" in vals and uses_spindle and not 8000 <= vals["S"] <= 26000:
            warnings.append(f"Line {n}: spindle speed S{vals['S']:g} is outside 8,000-26,000 rpm; "
                            f"the mill will clamp it.")
        # Modal state
        for g in g_codes:
            gi = int(g)
            if gi == 20:
                unit = 25.4
            elif gi == 21:
                unit = 1.0
            elif gi in (0, 1, 2, 3):
                motion = gi
            elif gi == 80:
                motion = None
        if "F" in vals:
            feed = vals["F"] * unit
        # Rebuild the line without M6, coolant codes and T words
        out = line
        if any(m in (6, 7, 8, 9) for m in map(int, m_codes)) or "T" in vals:
            parts = [f"{k}{v}" for k, v in words
                     if k != "T" and not (k == "M" and int(float(v)) in (6, 7, 8, 9))]
            out = " ".join(parts)
        if out:
            lines.append(out)
        # Motion, for bounds, preview and time estimate
        axes = {a: vals[a] * unit for a in "XYZ" if a in vals}
        if not axes or motion is None or any(int(g) in (4, 28, 30) for g in g_codes):
            continue
        if motion in (1, 2, 3) and not feed:
            errors.append(f"Line {n}: cutting move with no feed rate (F) set.")
            continue
        start = dict(pos)
        end = {a: axes.get(a, pos[a]) for a in "XYZ"}
        pos.update({a: v for a, v in end.items() if v is not None})
        if any(start[a] is None for a in "XY") or None in end.values():
            grow(end["X"], end["Y"], end["Z"])
            continue
        pts = [(start["X"], start["Y"], start["Z"] if start["Z"] is not None else end["Z"])]
        if motion in (2, 3):
            arc = _arc(start, end, vals, unit, motion == 2)
            if arc is None:
                errors.append(f"Line {n}: arc without a valid I/J or R.")
                continue
            pts += arc
        pts.append((end["X"], end["Y"], end["Z"]))
        length = 0.0
        for (x0, y0, z0), (x1, y1, z1) in zip(pts, pts[1:]):
            grow(x1, y1, z1)
            length += math.dist((x0, y0, z0), (x1, y1, z1))
            if len(segments) < max_preview_segments:
                segments.append([round(x0, 3), round(y0, 3), round(x1, 3), round(y1, 3),
                                 0 if motion == 0 else 1, round(z1, 3)])
        est_s += length / ((RAPID_MM_MIN if motion == 0 else feed) / 60.0)

    if dropped["%"]:
        warnings.append(f"Removed {dropped['%']} '%' line(s) (they would flush the mill's queue).")
    if dropped["M6"] or len(tools) > 1:
        if len(tools) > 1:
            errors.append(f"The file uses {len(tools)} tools (T{', T'.join(map(str, sorted(tools)))}). "
                          f"Tool changes aren't supported yet: split it into one file per tool.")
        else:
            warnings.append("Removed tool-change (M6) lines: put the right tool in before you start.")
    if dropped["coolant"]:
        warnings.append("Removed coolant codes (M7/M8/M9): the Othermill has no coolant.")
    if not uses_spindle and any(s[4] == 1 for s in segments):
        warnings.append("The file never turns the spindle on (M3).")
    final = {a: [round(lo, 3), round(hi, 3)] if lo <= hi else None for a, (lo, hi) in bounds.items()}
    return {"lines": lines, "errors": errors, "warnings": warnings, "bounds": final,
            "estimate_s": round(est_s), "uses_spindle": uses_spindle, "preview": segments,
            "line_count": len(lines)}


def _arc(start, end, vals, unit, clockwise, step_deg=5.0):
    """Points along an XY arc (excluding the start and end points)."""
    x0, y0, x1, y1 = start["X"], start["Y"], end["X"], end["Y"]
    if "R" in vals:
        r = vals["R"] * unit
        d = math.hypot(x1 - x0, y1 - y0)
        if d == 0 or abs(r) < d / 2 - 1e-6:
            return None
        h = math.sqrt(max(r * r - d * d / 4, 0))
        mx, my = (x0 + x1) / 2, (y0 + y1) / 2
        ux, uy = (y0 - y1) / d, (x1 - x0) / d   # unit normal to the chord
        sign = 1 if clockwise == (r < 0) else -1
        cx, cy = mx + sign * h * ux, my + sign * h * uy
    elif "I" in vals or "J" in vals:
        cx, cy = x0 + vals.get("I", 0) * unit, y0 + vals.get("J", 0) * unit
    else:
        return None
    a0, a1 = math.atan2(y0 - cy, x0 - cx), math.atan2(y1 - cy, x1 - cx)
    radius = math.hypot(x0 - cx, y0 - cy)
    sweep = a1 - a0
    if clockwise and sweep >= 0:
        sweep -= 2 * math.pi
    elif not clockwise and sweep <= 0:
        sweep += 2 * math.pi
    steps = max(int(abs(math.degrees(sweep)) / step_deg), 1)
    z0 = start["Z"] if start["Z"] is not None else end["Z"]
    pts = []
    for i in range(1, steps):
        a = a0 + sweep * i / steps
        z = z0 + (end["Z"] - z0) * i / steps
        pts.append((cx + radius * math.cos(a), cy + radius * math.sin(a), z))
    return pts


def travel_problems(bounds, g55, limits):
    """Where the job, placed at the G55 origin, would go past the machine's travel."""
    problems = []
    for a in "xyz":
        b, lim = bounds.get(a), limits.get(a, {})
        if not b or lim.get("min") is None:
            continue
        lo, hi = b[0] + g55.get(a, 0), b[1] + g55.get(a, 0)
        if lo < lim["min"] - 1e-6:
            problems.append(f"{a.upper()} would reach {lo:.2f} mm, below the travel limit {lim['min']:g} mm")
        if hi > lim["max"] + 1e-6:
            problems.append(f"{a.upper()} would reach {hi:.2f} mm, past the travel limit {lim['max']:g} mm")
    return problems
