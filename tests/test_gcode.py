# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from swarf import gcode


class CheckTests(unittest.TestCase):
    def check(self, text):
        return gcode.check(text)

    def test_percent_lines_removed_with_warning(self):
        r = self.check("%\nG21 G90\nG1 X1 F100\n%\n")
        self.assertEqual(r["errors"], [])
        self.assertEqual(r["lines"], ["G21 G90", "G1 X1 F100"])
        self.assertTrue(any("'%'" in w for w in r["warnings"]))

    def test_realtime_characters_inside_a_line_are_refused(self):
        for bad in ("G1 X1 F100 !", "G1 X1~", "G1 X1 %"):
            self.assertTrue(self.check(bad)["errors"], bad)

    def test_unsupported_codes_are_refused(self):
        for code in ("M4 S10000", "G43 H1", "G41 D1", "G81 X1 Y1 Z-1 R1", "G54", "G59.1",
                     "G92 X0", "G10 L20 P2 X0", "G28", "G38.2 Z-5 F50", "M0"):
            self.assertTrue(self.check(code)["errors"], code)

    def test_comments_and_line_numbers_are_stripped(self):
        r = self.check("N10 G1 X1 F100 (move) ; note\n(only a comment)\n")
        self.assertEqual(r["lines"], ["G1 X1 F100"])

    def test_single_tool_change_removed_multiple_refused(self):
        r = self.check("T1 M6\nG1 X1 F100\n")
        self.assertEqual(r["errors"], [])
        self.assertEqual(r["lines"], ["G1 X1 F100"])
        self.assertTrue(r["warnings"])
        r = self.check("T1 M6\nG1 X1 F100\nT2 M6\nG1 X2\n")
        self.assertTrue(any("2 tools" in e for e in r["errors"]))

    def test_inches_converted_for_bounds(self):
        r = self.check("G20 G90\nG0 X0 Y0 Z0.1\nG1 Z-0.01 F5\nG1 X1 Y0.5 F10\n")
        self.assertEqual(r["bounds"]["x"], [0.0, 25.4])
        self.assertEqual(r["bounds"]["y"], [0.0, 12.7])
        self.assertAlmostEqual(r["bounds"]["z"][0], -0.254)

    def test_full_circle_bounds(self):
        r = self.check("G21\nG0 X10 Y0 Z1\nG1 Z-0.1 F100\nG2 X10 Y0 I-10 J0 F200\n")
        self.assertEqual(r["errors"], [])
        lo, hi = r["bounds"]["x"]
        self.assertAlmostEqual(lo, -10, delta=0.05)
        self.assertAlmostEqual(hi, 10, delta=0.05)
        lo, hi = r["bounds"]["y"]
        self.assertAlmostEqual(lo, -10, delta=0.05)
        self.assertAlmostEqual(hi, 10, delta=0.05)

    def test_cut_without_feed_refused(self):
        self.assertTrue(self.check("G21\nG0 X0 Y0\nG1 X5\n")["errors"])

    def test_spindle_and_time_estimate(self):
        r = self.check("G21\nM3 S16500\nG0 X0 Y0 Z1\nG1 X60 F600\n")
        self.assertTrue(r["uses_spindle"])
        self.assertAlmostEqual(r["estimate_s"], 6, delta=1)

    def test_travel_problems(self):
        limits = {"x": {"min": 0, "max": 145.6}, "y": {"min": 0, "max": 119.1}, "z": {"min": -60.1, "max": 0}}
        bounds = {"x": [0, 50], "y": [0, 20], "z": [-1, 2]}
        self.assertEqual(gcode.travel_problems(bounds, {"x": 10, "y": 10, "z": -30}, limits), [])
        problems = gcode.travel_problems(bounds, {"x": 120, "y": 10, "z": -1}, limits)
        self.assertEqual(len(problems), 2)  # X past 145.6, Z above 0


if __name__ == "__main__":
    unittest.main()
