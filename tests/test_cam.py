# SPDX-License-Identifier: GPL-3.0-or-later
"""Board readers (Gerber, Excellon, KiCad), toolpaths and the tool library."""

import math
import tempfile
import unittest
from pathlib import Path

from swarf import gcode
from swarf import geometry as geo
from swarf.board import load_board
from swarf.cam import CamError, make_jobs
from swarf.gerber import Gerber, read_excellon
from swarf.kicad import read_kicad
from swarf.tools import DEFAULT_TOOLS, Library, ToolError

BLINKY = Path(__file__).resolve().parent.parent / "examples" / "blinky"


def blinky_files():
    return [(p.name, p.read_bytes()) for p in sorted(BLINKY.glob("blinky*")) if p.suffix != ".py"]


def area_of(shapes, res=0.01):
    xs = [b for s in shapes for b in s.bounds()]
    r = geo.Raster(min(xs[0::4]) - 1, min(xs[1::4]) - 1, max(xs[2::4]) + 1, max(xs[3::4]) + 1, res)
    return r.draw(shapes).area()


class GeometryTests(unittest.TestCase):
    def test_disk_and_rounded_rect_areas(self):
        self.assertAlmostEqual(area_of([geo.disk(0, 0, 1)]), math.pi, delta=0.01)
        self.assertAlmostEqual(area_of([geo.rect(0, 0, 2, 1, 30, corner=0.2)]), 2 - (4 - math.pi) * 0.04, delta=0.01)

    def test_contours_go_round_outside_and_inside(self):
        ring = geo.Shape([[(0, 0), (4, 0), (4, 4), (0, 4)], [(1, 1), (3, 1), (3, 3), (1, 3)]])
        loops = geo.Raster(-1, -1, 5, 5, 0.02).draw([ring]).contours()
        areas = sorted(round(geo.polygon_area(l), 1) for l in loops)
        self.assertEqual(areas, [-4.0, 16.0])  # hole runs clockwise, outside counter-clockwise

    def test_clear_polarity_removes_copper(self):
        shapes = [geo.disk(0, 0, 2), geo.Shape([[(0, 0)]], 1, dark=False)]
        self.assertAlmostEqual(area_of(shapes), math.pi * 3, delta=0.02)


class GerberTests(unittest.TestCase):
    def test_blinky_loads(self):
        board = load_board(blinky_files())
        s = board.summary()
        self.assertEqual(s["size"], [34.0, 24.0])
        self.assertEqual(s["holes"], 12)
        self.assertTrue(s["outline"])
        self.assertEqual(s["warnings"], [])
        self.assertEqual(len(board.loops), 1)

    def test_macro_pad_is_the_right_size(self):
        g = Gerber((BLINKY / "blinky-F_Cu.gbr").read_text())
        pad = [s for s in g.shapes if s.net == "OUT" and s.kind == "pad"]
        self.assertEqual(len(pad), 9 + 1)  # the 0805 macro (9 primitives) + the DIP pad
        macro = pad[1:] if len(pad[0].rings[0]) == 1 else pad[:-1]
        expected = 1.0 * 1.3 - (4 - math.pi) * 0.25 ** 2
        self.assertAlmostEqual(area_of(macro), expected, delta=0.03)

    def test_arc_outline_has_rounded_corners(self):
        board = load_board(blinky_files())
        area = abs(geo.polygon_area(board.loops[0]))
        self.assertAlmostEqual(area, 34 * 24 - (4 - math.pi) * 4, delta=0.05)

    def test_inch_units_and_regions(self):
        text = "%FSLAX24Y24*%\n%MOIN*%\nG36*\nX0Y0D02*\nX10000Y0D01*\nX10000Y10000D01*\nX0Y10000D01*\nX0Y0D01*\nG37*\nM02*\n"
        g = Gerber(text)
        self.assertAlmostEqual(area_of(g.shapes, 0.02), 25.4 ** 2, delta=1.0)

    def test_excellon_formats(self):
        holes, _ = read_excellon("M48\nMETRIC\nT1C0.8\n%\nT1\nX10.5Y-2.25\nM30\n")
        self.assertEqual(holes[0].points, [(10.5, -2.25)])
        holes, _ = read_excellon("M48\nINCH,LZ\nT1C0.035\n%\nT1\nX01Y005\nM30\n")
        self.assertAlmostEqual(holes[0].points[0][0], 25.4, places=3)   # 01 -> 01.0000 in
        self.assertAlmostEqual(holes[0].points[0][1], 12.7, places=3)   # 005 -> 00.5000 in
        holes, _ = read_excellon("M48\nINCH,TZ\nT1C0.035\n%\nT1\nX10000Y5000\nM30\n")
        self.assertAlmostEqual(holes[0].points[0][0], 25.4, places=3)
        holes, _ = read_excellon("M48\nMETRIC\n; #@! TA.AperFunction,Plated,PTH,ViaDrill\nT1C0.3\n%\nT1\nX1.0Y1.0\nX2.0Y2.0G85X3.0Y2.0\nM30\n")
        self.assertTrue(holes[0].via)
        self.assertEqual(holes[1].points, [(2.0, 2.0), (3.0, 2.0)])

    def test_bad_macro_expression_is_refused_without_eval(self):
        text = "%FSLAX46Y46*%\n%MOMM*%\n%AMBAD*\n1,1,__import__('os'),0,0*%\n%ADD10BAD,1*%\nD10*\nX0Y0D03*\nM02*\n"
        g = Gerber(text)
        self.assertEqual(g.shapes, [])
        self.assertTrue(g.warnings)


KICAD = """(kicad_pcb (version 20240108) (generator "test")
  (net 0 "") (net 1 "GND")
  (gr_rect (start 0 0) (end 20 -10) (stroke (width 0.1)) (layer "Edge.Cuts"))
  (footprint "R" (layer "F.Cu") (at 10 -5 90)
    (pad "1" smd rect (at 1 0 90) (size 1 2) (layers "F.Cu") (net 1 "GND"))
    (pad "2" thru_hole circle (at -1 0 90) (size 1.6 1.6) (drill 0.8) (layers "*.Cu") (net 0 ""))
    (pad "3" smd custom (at 0 3 90) (size 0.5 0.5) (layers "F.Cu")
      (options (anchor circle)) (primitives (gr_poly (pts (xy 0 0) (xy 1 0) (xy 1 1)) (width 0)))))
  (segment (start 2 -2) (end 6 -2) (width 0.25) (layer "B.Cu") (net "GND"))
  (via (at 4 -8) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "GND"))
  (zone (net 1) (net_name "GND") (layer "F.Cu")
    (filled_polygon (layer "F.Cu") (pts (xy 15 -2) (xy 18 -2) (xy 18 -4) (xy 15 -4))))
)"""


class KicadTests(unittest.TestCase):
    def test_reads_pads_tracks_vias_zones_and_outline(self):
        b = read_kicad(KICAD)
        self.assertEqual(len(b.loops), 1)
        self.assertEqual(b.bounds(), (0.0, 0.0, 20.0, 10.0))  # Y flipped to point up
        rect_pad = next(s for s in b.copper["top"] if s.net == "GND" and s.kind == "pad")
        xs = [p[0] for p in rect_pad.rings[0]]
        ys = [p[1] for p in rect_pad.rings[0]]
        # footprint turned 90° (counter-clockwise on screen): pad at local x=+1 ends up above
        self.assertAlmostEqual(sum(xs) / 4, 10.0, places=6)
        self.assertAlmostEqual(sum(ys) / 4, 6.0, places=6)
        self.assertAlmostEqual(max(xs) - min(xs), 2.0, places=6)  # long side now along X
        self.assertTrue(any(s.kind == "zone" for s in b.copper["top"]))
        self.assertTrue(any(s.kind == "track" for s in b.copper["bottom"]))
        self.assertEqual(sorted((h.diameter, h.via) for h in b.holes), [(0.3, True), (0.8, False)])
        custom = [s for s in b.copper["top"] if s.kind == "pad" and s.net is None]
        self.assertGreaterEqual(len(custom), 3)  # thru-hole pad, custom anchor and its polygon

    def test_rejects_other_files(self):
        with self.assertRaises(ValueError):
            read_kicad("(kicad_sch (version 1))")
        with self.assertRaises(ValueError):
            read_kicad("(kicad_pcb (")


class CamTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.board = load_board(blinky_files())

    def test_jobs_are_valid_gcode_inside_the_material(self):
        res = make_jobs(self.board)
        self.assertEqual([j["tool"] for j in res["jobs"]], ["1/64 in flat end mill", "1/32 in flat end mill"])
        self.assertEqual(res["warnings"], [])
        for job in res["jobs"]:
            check = gcode.check(job["gcode"])
            self.assertEqual(check["errors"], [], job["name"])
            self.assertTrue(check["uses_spindle"])
            b = check["bounds"]
            self.assertGreaterEqual(b["x"][0], 0)
            self.assertGreaterEqual(b["y"][0], 0)
            self.assertLessEqual(b["x"][1], res["size"][0])
            self.assertLessEqual(b["y"][1], res["size"][1])
        traces, cuts = (gcode.check(j["gcode"])["bounds"]["z"] for j in res["jobs"])
        self.assertAlmostEqual(traces[0], -0.1)
        self.assertAlmostEqual(cuts[0], -1.65)

    def test_feeds_and_speeds_come_from_the_library(self):
        tools = [dict(t) for t in DEFAULT_TOOLS]
        tools[0]["feed"] = 123
        tools[0]["rpm"] = 15000
        job = make_jobs(self.board, {"holes": False, "outline": False}, tools)["jobs"][0]
        self.assertIn("M3 S15000", job["gcode"])
        self.assertIn("F123", job["gcode"])

    def test_clearance_adds_passes(self):
        one = make_jobs(self.board, {"holes": False, "outline": False})["stats"]["traces"]
        more = make_jobs(self.board, {"holes": False, "outline": False, "clearance": 1.0})["stats"]["traces"]
        self.assertEqual(one["passes"], 1)
        self.assertEqual(more["passes"], 5)  # 0.4 mm tool in 0.2 mm steps: 0.4 + 4 x 0.2 >= 1 mm
        self.assertGreater(more["length_mm"], one["length_mm"] * 2)

    def test_bottom_side_is_mirrored(self):
        top = gcode.check(make_jobs(self.board, {"traces": False, "outline": False})["jobs"][0]["gcode"])
        bottom = gcode.check(make_jobs(self.board, {"side": "bottom", "traces": False, "outline": False})["jobs"][0]["gcode"])
        w = 34 + 2 * 2
        self.assertAlmostEqual(top["bounds"]["x"][0], w - bottom["bounds"]["x"][1], delta=0.01)

    def test_narrow_gap_is_reported_with_a_better_tool(self):
        b = load_board(blinky_files())
        b.copper["top"] = [geo.disk(10, 10, 0.5, net="A"), geo.disk(11.3, 10, 0.5, net="B")]  # 0.3 mm gap
        res = make_jobs(b, {"holes": False, "outline": False})
        self.assertTrue(any("too wide to fit" in w for w in res["warnings"]))
        self.assertEqual(res["stats"]["suggested_tool"], "flat-1/100")
        res = make_jobs(b, {"holes": False, "outline": False, "trace_tool": "flat-1/100"})
        self.assertFalse(any("too wide" in w for w in res["warnings"]))

    def test_same_net_copper_may_run_together(self):
        b = load_board(blinky_files())
        b.copper["top"] = [geo.disk(10, 10, 0.5, net="A"), geo.disk(11.3, 10, 0.5, net="A")]
        res = make_jobs(b, {"holes": False, "outline": False})
        self.assertFalse(any("too wide" in w for w in res["warnings"]))

    def test_huge_board_is_refused_not_rendered(self):
        b = load_board(blinky_files())
        b.copper["top"].append(geo.disk(1e6, 1e6, 1))
        b.loops = []
        with self.assertRaises(CamError):
            make_jobs(b)

    def test_bad_options_are_refused(self):
        with self.assertRaises(CamError):
            make_jobs(self.board, {"trace_tool": "nope"})
        with self.assertRaises(CamError):
            make_jobs(self.board, {"thickness": 50})


class ToolLibraryTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.lib = Library(Path(self.dir.name) / "tools.json")

    def tearDown(self):
        self.dir.cleanup()

    def test_defaults_then_save_then_reset(self):
        self.assertEqual([t["id"] for t in self.lib.tools()], [t["id"] for t in DEFAULT_TOOLS])
        tools = self.lib.tools()
        tools[0]["feed"] = 500
        tools.append({"name": "My 0.2 mm V-bit", "kind": "vbit", "diameter": 0.2, "angle": 20, "rpm": 20000,
                      "feed": 300, "plunge": 100, "pass_depth": 0.1, "stepover": 0.4})
        self.lib.save(tools)
        again = self.lib.tools()
        self.assertEqual(again[0]["feed"], 500)
        self.assertEqual(again[-1]["id"], "My 0.2 mm V-bit")
        self.lib.reset()
        self.assertEqual(self.lib.tools()[0]["feed"], DEFAULT_TOOLS[0]["feed"])

    def test_unsafe_values_are_refused(self):
        tools = self.lib.tools()
        for field, value in (("rpm", 40000), ("feed", 9000), ("diameter", -1), ("pass_depth", "deep")):
            bad = [dict(t) for t in tools]
            bad[0][field] = value
            with self.assertRaises(ToolError):
                self.lib.save(bad)
        with self.assertRaises(ToolError):
            self.lib.save([])


if __name__ == "__main__":
    unittest.main()
