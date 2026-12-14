# SPDX-License-Identifier: GPL-3.0-or-later
"""Driver tests against the simulated mill (no hardware needed)."""

import re
import time
import unittest

from swarf.g2core import G2Core, MachineError
from swarf.sim import SimMill

DEMO = "G21 G90\nM3 S16500\nG0 Z1\nG0 X0 Y0\nG1 Z-0.1 F200\nG1 X20 F300\nG1 Y10\nG1 X0\nG1 Y0\nG0 Z1\nM5\n"


def wait_for(pred, timeout=20, what="condition"):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {what}")


class MachineTests(unittest.TestCase):
    def setUp(self):
        self.sim = SimMill(speed=40)
        self.m = G2Core(self.sim.path)
        self.m.connect()

    def tearDown(self):
        self.m.disconnect()
        self.sim.close()

    def idle(self, timeout=30):
        wait_for(lambda: self.m.activity is None, timeout, f"idle (was {self.m.activity})")

    def home(self):
        self.m.home()
        self.idle()
        self.assertTrue(self.m.position_trusted, self.m.message)

    def place_origin(self):
        self.m.jog_step("x", 20)
        self.m.jog_step("y", 20)
        self.m.jog_step("z", -30)
        self.m.set_origin("xyz")

    def sent_since(self, n):
        return self.sim.received[n:]

    # ------------------------------------------------------------ basics
    def test_connect_reads_limits_and_firmware(self):
        self.assertEqual(self.m.info["fb"], 101.14)
        self.assertEqual(self.m.limits["x"]["max"], 145.6)
        self.assertEqual(self.m.limits["z"]["min"], -60.1)

    def test_no_motion_before_homing(self):
        for call in (lambda: self.m.jog_step("x", 1), self.m.go_loading,
                     lambda: self.m.jog_start("x", 1), self.m.run_job):
            with self.assertRaises(MachineError):
                call()

    def test_home_then_step_jog_clamps_to_travel(self):
        self.home()
        self.m.jog_step("x", 2.54)
        self.assertAlmostEqual(self.m.state["mpox"], 2.54, places=3)
        self.m.jog_step("z", -100)
        self.assertAlmostEqual(self.m.state["mpoz"], -60.1, places=3)
        with self.assertRaises(MachineError):
            self.m.jog_step("z", -1)

    def test_loading_and_back(self):
        self.home()
        self.m.go_loading()
        self.idle()
        self.assertAlmostEqual(self.m.state["mpoy"], 114.5, places=3)
        self.m.go_origin()
        self.idle()
        self.assertAlmostEqual(self.m.state["mpoy"], 0, places=3)

    # ------------------------------------------------------------ hold-to-jog
    def test_hold_jog_stops_when_released(self):
        self.home()
        n = len(self.sim.received)
        self.m.jog_start("y", 1)
        for _ in range(4):
            self.m.jog_beat()
            time.sleep(0.1)
        self.m.jog_stop()
        time.sleep(0.1)  # let the simulator finish reading what we sent
        self.assertIsNone(self.m.activity)
        y = self.m.state["mpoy"]
        self.assertGreater(y, 0)
        self.assertLess(y, 119.1)
        sent = self.sent_since(n)
        self.assertIn("\x04", sent)
        self.assertIn("M30", sent)

    def test_hold_jog_stops_itself_when_screen_goes_quiet(self):
        self.home()
        self.m.jog_start("x", 1)
        wait_for(lambda: self.m.activity is None, 3, "watchdog stop")
        self.assertIn("lost contact", self.m.message)
        self.assertLess(self.m.state["mpox"], 145.6)

    # ------------------------------------------------------------ jobs
    def test_job_runs_to_completion_with_progress(self):
        self.home()
        self.place_origin()
        check = self.m.load_job("demo.nc", DEMO)
        self.assertEqual(check["errors"], [])
        self.m.run_job()
        self.idle(60)
        self.assertEqual(self.m.job.state, "done", self.m.message)
        self.assertEqual(self.m.state.get("line"), len(check["lines"]))

    def test_job_that_leaves_travel_is_refused(self):
        self.home()
        self.m.set_origin("xyz")  # origin at machine 0,0,0: Z+1 is above the top of travel
        self.m.load_job("demo.nc", DEMO)
        with self.assertRaises(MachineError) as e:
            self.m.run_job()
        self.assertIn("doesn't fit", str(e.exception))

    def test_job_refused_with_lid_open_if_it_uses_the_spindle(self):
        self.home()
        self.place_origin()
        self.m.load_job("demo.nc", DEMO)
        self.sim.set_lid(True)
        time.sleep(0.1)
        with self.assertRaises(MachineError):
            self.m.run_job()

    def test_moves_allowed_with_lid_open(self):
        self.home()
        self.sim.set_lid(True)
        time.sleep(0.1)
        self.m.jog_step("x", 5)
        self.assertAlmostEqual(self.m.state["mpox"], 5, places=3)

    def test_rejected_line_fails_the_job(self):
        self.home()
        self.place_origin()
        self.m.load_job("bad.nc", "G21\nG0 X1 Y1 Z1\nG1 X2 F100\nG94\nG1 X3\n")
        self.m.run_job()
        self.idle(30)
        self.assertEqual(self.m.job.state, "failed")
        self.assertIn("142", self.m.job.error)

    def test_pause_and_resume(self):
        self.home()
        self.place_origin()
        long_job = "G21\nG0 X0 Y0 Z1\nG1 Z-0.1 F100\n" + "G1 X40 F60\nG1 X0\n" * 3
        self.m.load_job("long.nc", long_job)
        self.m.run_job()
        wait_for(lambda: self.m.state.get("stat") == 5, 10, "running")
        self.m.pause()
        wait_for(lambda: self.m.state.get("hold"), 5, "hold")
        x = self.m.state["mpox"]
        time.sleep(0.3)
        self.assertAlmostEqual(self.m.state["mpox"], x, places=3)
        self.m.resume()
        wait_for(lambda: self.m.state.get("hold") == 0, 5, "resume")
        self.m.stop()
        self.idle()
        self.assertEqual(self.m.job.state, "stopped")

    # ------------------------------------------------------------ lid, spindle, console
    def long_job(self):
        self.home()
        self.place_origin()
        self.m.load_job("long.nc", "G21\nM3 S16500\nG0 X0 Y0 Z1\nG1 Z-0.1 F100\n" + "G1 X40 F60\nG1 X0\n" * 3)
        self.m.run_job()
        wait_for(lambda: self.m.state.get("stat") == 5 and self.m.state.get("sps"), 10, "cutting")

    def test_lid_opening_mid_job_holds_and_cuts_the_spindle(self):
        self.long_job()
        n = len(self.sim.received)
        self.sim.set_lid(True)
        wait_for(lambda: self.m.state.get("hold"), 5, "hold")
        self.assertIn("!", self.sent_since(n))
        self.assertEqual(self.m.state["sps"], 0)
        x = self.m.state["mpox"]
        time.sleep(0.3)
        self.assertAlmostEqual(self.m.state["mpox"], x, places=3)
        self.assertTrue(self.m.snapshot()["lid_paused"])
        self.sim.set_lid(False)
        with self.assertRaises(MachineError):
            self.m.resume()  # the spindle is off: resuming would cut without it
        self.m.stop()
        self.idle()
        self.assertEqual(self.m.job.state, "stopped")
        self.m.jog_step("x", 3)  # moves work again after the stop
        self.assertEqual(self.m.state.get("hold"), 0)

    def test_spindle_buttons_and_lid(self):
        self.m.spindle_on(12000)  # works before homing: the spindle doesn't move an axis
        wait_for(lambda: self.m.state.get("sps") == 12000, 5, "spindle on")
        n = len(self.sim.received)
        self.sim.set_lid(True)
        wait_for(lambda: self.m.state.get("sps") == 0, 5, "spindle cut")
        wait_for(lambda: "M5" in self.sent_since(n), 5, "Swarf's own spindle off")
        with self.assertRaises(MachineError):
            self.m.spindle_on(12000)
        with self.assertRaises(MachineError):
            self.m.spindle_on(40000)
        self.m.spindle_off()

    def test_interlock_off_lets_the_spindle_run_with_the_lid_open(self):
        self.m.set_interlock(False)
        self.assertEqual(self.sim.saf, 0)
        self.sim.set_lid(True)
        time.sleep(0.1)
        self.assertFalse(self.m.snapshot()["lid_open"])
        self.m.spindle_on(10000)
        wait_for(lambda: self.m.state.get("sps") == 10000, 5, "spindle on")
        self.m.spindle_off()
        self.m.set_interlock(True)
        self.assertEqual(self.sim.saf, 1)
        self.assertTrue(self.m.snapshot()["lid_open"])

    def test_console(self):
        self.assertIn("fb", str(self.m.console('{"sys":null}')["reply"]))
        self.assertEqual(self.m.console("G21")["status"], 0)
        self.assertIn("not supported", self.m.console("G99")["status_text"])
        for bad in ("!", "~", "%", "$saf=0", "M4 S10000", "G0 X5", "a\x04", "G0 Y1" * 50):
            with self.assertRaises(MachineError, msg=bad):
                self.m.console(bad)
        self.home()
        self.m.console("G0 G53 X5")
        wait_for(lambda: abs(self.m.state["mpox"] - 5) < 1e-3, 10, "console move")
        self.sim.set_lid(True)
        time.sleep(0.1)
        with self.assertRaises(MachineError):
            self.m.console("M3 S12000")

    # ------------------------------------------------------------ probing
    def test_touch_off_sets_z_zero_on_the_surface(self):
        self.home()
        self.m.jog_step("z", -30)
        n = len(self.sim.received)
        self.m.probe_z()
        self.idle()
        self.assertIn("Z zero set", self.m.message)
        self.assertAlmostEqual(self.sim.g55["z"], -40.0, delta=0.05)
        self.assertAlmostEqual(self.m.state["posz"], 2.0, delta=0.05)
        sent = self.sent_since(n)
        self.assertEqual(sum(1 for line in sent if line.startswith("G38.3")), 2)
        self.assertFalse([line for line in sent if re.search(r"M0*3(?!\d)", line)])  # spindle stays off

    def test_touch_off_that_finds_nothing_lifts_back_and_sets_nothing(self):
        self.home()
        self.m.jog_step("z", -30)
        self.sim.surface_z = None
        before = dict(self.sim.g55)
        self.m.probe_z(max_mm=5)
        self.idle()
        self.assertIn("without touching", self.m.message)
        self.assertEqual(self.sim.g55, before)
        self.assertAlmostEqual(self.m.state["mpoz"], -30.0, delta=0.05)

    def test_touch_off_needs_homing(self):
        with self.assertRaises(MachineError):
            self.m.probe_z()

    def test_stop_while_idle_sends_nothing(self):
        self.home()
        n = len(self.sim.received)
        self.m.stop()
        time.sleep(0.2)
        self.assertEqual(self.sent_since(n), [])

    # ------------------------------------------------------------ E-stop
    def test_estop_during_job_never_sends_hold_and_requires_rehome(self):
        self.home()
        self.place_origin()
        long_job = "G21\nG0 X0 Y0 Z1\nG1 Z-0.1 F100\n" + "G1 X40 F60\nG1 X0\n" * 3
        self.m.load_job("long.nc", long_job)
        self.m.run_job()
        wait_for(lambda: self.m.state.get("stat") == 5, 10, "running")
        n = len(self.sim.received)
        self.sim.press_estop()
        wait_for(lambda: self.m.activity is None, 5, "job to stop")
        self.assertEqual(self.m.job.state, "stopped")
        self.assertFalse(self.m.position_trusted)
        # The Stop and Pause buttons must not send anything during the E-stop.
        self.m.stop()
        with self.assertRaises(MachineError):
            self.m.pause()
        time.sleep(0.2)
        sent = self.sent_since(n)
        self.assertNotIn("!", sent)
        self.assertNotIn("\x04", sent)
        with self.assertRaises(MachineError):
            self.m.jog_step("x", 1)
        with self.assertRaises(MachineError):
            self.m.home()  # button still pressed
        self.sim.release_estop()
        time.sleep(0.1)
        self.home()
        self.assertFalse(self.sim.stuck_hold)


if __name__ == "__main__":
    unittest.main()
