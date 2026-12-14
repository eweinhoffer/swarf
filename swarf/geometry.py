# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Swarf contributors
"""Plane geometry for PCB CAM, with only the standard library.

Every copper feature is a `Shape`: one or more rings of points, grown by a radius.
- a ring of 1 point grown by r is a round pad or via;
- a ring of 2 points grown by r is a track (a "capsule");
- rings of 3 or more points are a filled polygon (even-odd, so holes work), grown by r.
Growing a shape by the tool radius is then just adding to r, which keeps offsets exact.

Shapes are drawn onto a `Raster`: rows of filled runs on a fine grid (0.01-0.02 mm).
Unions and differences are run operations, and contours are traced along the pixel
edges and then simplified. Grid size sets accuracy (about half a pixel).
"""

import bisect
import math

ARC_TOL = 0.005  # mm: largest gap between a true arc and its straight segments
MAX_CELLS = 40_000  # grid cells per side (800 mm at 0.02 mm), so a bad file can't eat memory


class Shape:
    __slots__ = ("rings", "radius", "dark", "net", "kind")

    def __init__(self, rings, radius=0.0, dark=True, net=None, kind=""):
        self.rings = [[(float(x), float(y)) for x, y in ring] for ring in rings if ring]
        self.radius = float(radius)
        self.dark = dark
        self.net = net
        self.kind = kind

    def grown(self, d):
        s = Shape([], self.radius + d, self.dark, self.net, self.kind)
        s.rings = self.rings
        return s

    def bounds(self):
        xs = [p[0] for r in self.rings for p in r]
        ys = [p[1] for r in self.rings for p in r]
        r = self.radius
        return min(xs) - r, min(ys) - r, max(xs) + r, max(ys) + r

    def transformed(self, fn):
        s = Shape([], self.radius, self.dark, self.net, self.kind)
        s.rings = [[fn(x, y) for x, y in ring] for ring in self.rings]
        return s


def disk(x, y, r, **kw):
    return Shape([[(x, y)]], r, **kw)


def track(x1, y1, x2, y2, width, **kw):
    return Shape([[(x1, y1), (x2, y2)]], width / 2, **kw)


def rect(cx, cy, w, h, angle_deg=0.0, corner=0.0, **kw):
    """A w x h rectangle centred at (cx, cy), rotated, with rounded corners of radius `corner`."""
    corner = max(0.0, min(corner, w / 2, h / 2))
    hw, hh = w / 2 - corner, h / 2 - corner
    pts = [(-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)]
    if hw <= 1e-9 and hh <= 1e-9:
        pts = [(0.0, 0.0)]
    elif hw <= 1e-9:
        pts = [(0.0, -hh), (0.0, hh)]
    elif hh <= 1e-9:
        pts = [(-hw, 0.0), (hw, 0.0)]
    return Shape([[rotate(p, angle_deg, (cx, cy)) for p in pts]], corner, **kw)


def rotate(p, angle_deg, origin=(0.0, 0.0)):
    a = math.radians(angle_deg)
    c, s = math.cos(a), math.sin(a)
    return (origin[0] + p[0] * c - p[1] * s, origin[1] + p[0] * s + p[1] * c)


def arc_points(cx, cy, r, a0, sweep, tol=ARC_TOL):
    """Points on an arc from angle a0 (radians), sweeping `sweep` (radians, + = CCW)."""
    if r <= 0:
        return [(cx, cy)]
    step = 2 * math.acos(max(-1.0, min(1.0, 1 - tol / r))) if r > tol else math.pi / 4
    n = max(2, int(math.ceil(abs(sweep) / max(step, 1e-3))) + 1)
    return [(cx + r * math.cos(a0 + sweep * i / (n - 1)), cy + r * math.sin(a0 + sweep * i / (n - 1)))
            for i in range(n)]


def arc_through(p0, pm, p1, tol=ARC_TOL):
    """Points on the circular arc from p0 through pm to p1."""
    (x1, y1), (x2, y2), (x3, y3) = p0, pm, p1
    d = 2 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
    if abs(d) < 1e-12:
        return [p0, p1]
    ux = ((x1 * x1 + y1 * y1) * (y2 - y3) + (x2 * x2 + y2 * y2) * (y3 - y1) + (x3 * x3 + y3 * y3) * (y1 - y2)) / d
    uy = ((x1 * x1 + y1 * y1) * (x3 - x2) + (x2 * x2 + y2 * y2) * (x1 - x3) + (x3 * x3 + y3 * y3) * (x2 - x1)) / d
    r = math.hypot(x1 - ux, y1 - uy)
    a0 = math.atan2(y1 - uy, x1 - ux)
    am = math.atan2(y2 - uy, x2 - ux)
    a1 = math.atan2(y3 - uy, x3 - ux)
    ccw_to_m = (am - a0) % (2 * math.pi)
    ccw_to_1 = (a1 - a0) % (2 * math.pi)
    sweep = ccw_to_1 if ccw_to_m <= ccw_to_1 else ccw_to_1 - 2 * math.pi
    pts = arc_points(ux, uy, r, a0, sweep, tol)
    pts[0], pts[-1] = p0, p1
    return pts


def polygon_area(ring):
    a = 0.0
    for i in range(len(ring)):
        x1, y1 = ring[i - 1]
        x2, y2 = ring[i]
        a += x1 * y2 - x2 * y1
    return a / 2


# --------------------------------------------------------------------------- raster
class Raster:
    """Filled runs on a grid. Row j covers y0 + j*res .. y0 + (j+1)*res; runs are [start, end)."""

    def __init__(self, x0, y0, x1, y1, res):
        self.res = res
        self.x0, self.y0 = x0, y0
        self.ncols = max(1, int(math.ceil((x1 - x0) / res)))
        self.nrows = max(1, int(math.ceil((y1 - y0) / res)))
        if self.ncols > MAX_CELLS or self.nrows > MAX_CELLS:
            raise ValueError("The board is too big to work on at this resolution.")
        self.rows = [[] for _ in range(self.nrows)]

    def like(self):
        r = Raster.__new__(Raster)
        r.res, r.x0, r.y0, r.ncols, r.nrows = self.res, self.x0, self.y0, self.ncols, self.nrows
        r.rows = [[] for _ in range(self.nrows)]
        return r

    # ---- drawing
    def _span(self, xa, xb):
        s = int(math.ceil((xa - self.x0) / self.res - 0.5))
        e = int(math.floor((xb - self.x0) / self.res - 0.5)) + 1
        return max(s, 0), min(e, self.ncols)

    def shape_spans(self, shape):
        """Yield (row, start, end) for every run the shape covers (runs may overlap)."""
        res, y0, r = self.res, self.y0, shape.radius
        polys = [ring for ring in shape.rings if len(ring) >= 3]
        if polys:
            yield from self._fill(polys)
        if r > 0:
            for ring in shape.rings:
                n = len(ring)
                if n == 1:
                    yield from self._capsule(ring[0], ring[0], r)
                elif n == 2:
                    yield from self._capsule(ring[0], ring[1], r)
                else:
                    for i in range(n):
                        yield from self._capsule(ring[i - 1], ring[i], r)

    def _rows_between(self, ya, yb):
        res, y0 = self.res, self.y0
        ja = max(0, int(math.ceil((ya - y0) / res - 0.5)))
        jb = min(self.nrows - 1, int(math.floor((yb - y0) / res - 0.5)))
        return ja, jb

    def _fill(self, rings):
        res, y0 = self.res, self.y0
        xs = {}
        for ring in rings:
            n = len(ring)
            for i in range(n):
                (xa, ya), (xb, yb) = ring[i - 1], ring[i]
                if ya == yb:
                    continue
                if ya > yb:
                    xa, ya, xb, yb = xb, yb, xa, ya
                # rows whose centre yc satisfies ya <= yc < yb
                ja = max(0, int(math.ceil((ya - y0) / res - 0.5)))
                jb = min(self.nrows - 1, int(math.ceil((yb - y0) / res - 0.5)) - 1)
                if ja > jb:
                    continue
                k = (xb - xa) / (yb - ya)
                for j in range(ja, jb + 1):
                    yc = y0 + (j + 0.5) * res
                    xs.setdefault(j, []).append(xa + (yc - ya) * k)
        for j, row in xs.items():
            row.sort()
            for i in range(0, len(row) - 1, 2):
                s, e = self._span(row[i], row[i + 1])
                if e > s:
                    yield j, s, e

    def _capsule(self, p1, p2, r):
        (x1, y1), (x2, y2) = p1, p2
        res, y0 = self.res, self.y0
        ja, jb = self._rows_between(min(y1, y2) - r, max(y1, y2) + r)
        dx, dy = x2 - x1, y2 - y1
        length = math.hypot(dx, dy)
        quad = None
        if length > 1e-12:
            nx, ny = -dy / length * r, dx / length * r
            quad = [(x1 + nx, y1 + ny), (x2 + nx, y2 + ny), (x2 - nx, y2 - ny), (x1 - nx, y1 - ny)]
        r2 = r * r
        for j in range(ja, jb + 1):
            yc = y0 + (j + 0.5) * res
            lo, hi = math.inf, -math.inf
            for cx, cy in (p1, p2):
                t = r2 - (yc - cy) ** 2
                if t >= 0:
                    h = math.sqrt(t)
                    lo, hi = min(lo, cx - h), max(hi, cx + h)
            if quad:
                for i in range(4):
                    (xa, ya), (xb, yb) = quad[i - 1], quad[i]
                    if (ya <= yc <= yb) or (yb <= yc <= ya):
                        x = xa if ya == yb else xa + (yc - ya) * (xb - xa) / (yb - ya)
                        lo, hi = min(lo, x), max(hi, x)
            if lo <= hi:
                s, e = self._span(lo, hi)
                if e > s:
                    yield j, s, e

    def draw(self, shapes):
        """Draw shapes in order: dark ones add, clear ones remove (Gerber polarity)."""
        pending, clear = [], False
        for shape in shapes:
            if shape.dark == clear:  # polarity changes: settle what we have
                self._apply(pending, clear)
                pending, clear = [], not shape.dark
            pending.append(shape)
        self._apply(pending, clear)
        return self

    def _apply(self, shapes, clear):
        if not shapes:
            return
        add = [[] for _ in range(self.nrows)]
        for shape in shapes:
            for j, s, e in self.shape_spans(shape):
                add[j].append((s, e))
        for j in range(self.nrows):
            if add[j]:
                runs = merge(add[j])
                self.rows[j] = subtract(self.rows[j], runs) if clear else merge(self.rows[j] + runs)

    # ---- queries
    def contains(self, x, y):
        j = int((y - self.y0) / self.res)
        i = int((x - self.x0) / self.res)
        if not (0 <= j < self.nrows):
            return False
        row = self.rows[j]
        k = bisect.bisect_right(row, (i, math.inf)) - 1
        return k >= 0 and row[k][0] <= i < row[k][1]

    def empty(self):
        return not any(self.rows)

    def area(self):
        return sum(e - s for row in self.rows for s, e in row) * self.res ** 2

    # ---- contours
    def contours(self):
        """Closed boundary loops in mm. Outer loops run CCW, holes CW (inside on the left)."""
        edges = {}  # start vertex -> list of end vertices

        def add(a, b):
            edges.setdefault(a, []).append(b)

        empty = []
        for j in range(self.nrows + 1):
            below = self.rows[j - 1] if j > 0 else empty
            here = self.rows[j] if j < self.nrows else empty
            if j < self.nrows:
                for s, e in here:
                    add((s, j + 1), (s, j))   # left side, going down
                    add((e, j), (e, j + 1))   # right side, going up
            for s, e in subtract(here, below):   # bottom of filled area: going right
                for i in range(s, e):
                    add((i, j), (i + 1, j))
            for s, e in subtract(below, here):   # top of filled area: going left
                for i in range(e, s, -1):
                    add((i, j), (i - 1, j))
        loops = []
        while edges:
            start = next(iter(edges))
            loop = [start]
            cur, prev = start, None
            while True:
                outs = edges.get(cur)
                if not outs:
                    break
                if len(outs) == 1 or prev is None:
                    nxt = outs.pop()
                else:
                    din = (cur[0] - prev[0], cur[1] - prev[1])
                    # at a corner where two filled pixels touch diagonally, turn left
                    left = (-din[1], din[0])
                    nxt = next((o for o in outs if (o[0] - cur[0], o[1] - cur[1]) == left), outs[0])
                    outs.remove(nxt)
                if not outs:
                    del edges[cur]
                prev, cur = cur, nxt
                if cur == start:
                    break
                loop.append(cur)
            loops.append(_corners(loop))
        res, x0, y0 = self.res, self.x0, self.y0
        return [[(x0 + i * res, y0 + j * res) for i, j in loop] for loop in loops if len(loop) >= 3]

    def components(self):
        """Label 4-connected filled areas. Returns (labels per row, number of areas)."""
        parent = []

        def find(a):
            while parent[a] != a:
                parent[a] = parent[parent[a]]
                a = parent[a]
            return a

        labels = []
        prev, prev_lab = [], []
        for row in self.rows:
            lab = []
            k = 0
            for s, e in row:
                me = None
                while k < len(prev) and prev[k][1] <= s:
                    k += 1
                m = k
                while m < len(prev) and prev[m][0] < e:
                    other = find(prev_lab[m])
                    if me is None:
                        me = other
                    elif other != me:
                        parent[other] = me
                    m += 1
                if me is None:
                    me = len(parent)
                    parent.append(me)
                lab.append(me)
            labels.append(lab)
            prev, prev_lab = row, lab
        roots = {}
        final = [[roots.setdefault(find(a), len(roots)) for a in lab] for lab in labels]
        return final, len(roots)

    def label_at(self, labels, x, y, reach=2):
        """The area label at (x, y), looking up to `reach` pixels around it."""
        j0 = int((y - self.y0) / self.res)
        i0 = int((x - self.x0) / self.res)
        for d in range(reach + 1):
            for j in range(j0 - d, j0 + d + 1):
                if not (0 <= j < self.nrows):
                    continue
                row = self.rows[j]
                for i in (i0 - d, i0 + d) if d else (i0,):
                    k = bisect.bisect_right(row, (i, math.inf)) - 1
                    if k >= 0 and row[k][0] <= i < row[k][1]:
                        return labels[j][k]
        return None


def merge(runs):
    runs = sorted(runs)
    out = []
    for s, e in runs:
        if out and s <= out[-1][1]:
            if e > out[-1][1]:
                out[-1] = (out[-1][0], e)
        else:
            out.append((s, e))
    return out


def subtract(a, b):
    """Runs in a that are not in b (both sorted and merged)."""
    out, k = [], 0
    for s, e in a:
        while k < len(b) and b[k][1] <= s:
            k += 1
        m = k
        while m < len(b) and b[m][0] < e:
            if b[m][0] > s:
                out.append((s, b[m][0]))
            s = max(s, b[m][1])
            m += 1
        if s < e:
            out.append((s, e))
    return out


def _corners(loop):
    """Drop points in the middle of straight runs."""
    n = len(loop)
    out = []
    for i in range(n):
        a, b, c = loop[i - 1], loop[i], loop[(i + 1) % n]
        if (b[0] - a[0]) * (c[1] - b[1]) != (b[1] - a[1]) * (c[0] - b[0]):
            out.append(b)
    return out


def simplify(loop, tol, closed=True):
    """Douglas-Peucker. For closed loops the result is closed too (first point not repeated)."""
    if len(loop) < 4:
        return list(loop)
    if closed:
        # split at the point farthest from the first one
        far = max(range(len(loop)), key=lambda i: (loop[i][0] - loop[0][0]) ** 2 + (loop[i][1] - loop[0][1]) ** 2)
        a = _dp(loop[:far + 1], tol)
        b = _dp(loop[far:] + [loop[0]], tol)
        return a[:-1] + b[:-1]
    return _dp(loop, tol)


def _dp(pts, tol):
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        i, j = stack.pop()
        (x1, y1), (x2, y2) = pts[i], pts[j]
        dx, dy = x2 - x1, y2 - y1
        length = math.hypot(dx, dy)
        best, idx = 0.0, None
        for k in range(i + 1, j):
            x, y = pts[k]
            d = abs(dy * (x - x1) - dx * (y - y1)) / length if length > 1e-12 else math.hypot(x - x1, y - y1)
            if d > best:
                best, idx = d, k
        if idx is not None and best > tol:
            keep[idx] = True
            stack.append((i, idx))
            stack.append((idx, j))
    return [p for p, k in zip(pts, keep) if k]


def path_length(pts, closed=False):
    n = sum(math.dist(pts[i - 1], pts[i]) for i in range(1, len(pts)))
    return n + (math.dist(pts[-1], pts[0]) if closed and len(pts) > 1 else 0)
