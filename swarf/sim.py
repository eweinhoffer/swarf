# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Swarf contributors
"""A simulated Othermill Pro (g2core build 101) on a pseudo-terminal, for testing.

It models the firmware behaviour Swarf relies on: line-mode replies, status reports
every 250 ms, homing, the jog command, Ctrl-D kill, feed hold, E-stop shutdown, and the
trap where a feed hold sent during shutdown sticks until a power-cycle.
Positions are machine coordinates in mm; G55 work moves add the stored offset.
"""

import collections
import json
import math
import os
import pty
import re
import select
import threading
import time

LIMITS = {"x": (0.0, 145.6), "y": (0.0, 119.1), "z": (-60.1, 0.0)}
DEFAULT_FIELDS = ["mpox", "mpoy", "mpoz", "ofsx", "ofsy", "ofsz", "g55x", "g55y", "g55z", "unit",
                  "stat", "coor", "momo", "dist", "home", "mots", "plan", "line", "path", "frmo",
                  "prbe", "safe", "estp", "spc", "hold", "macs", "cycs", "sps"]
RAPID, HOME_SEARCH, JOG_START, JOG_MAX = 2600.0, 500.0, 209.0, 2000.0
KNOWN_G = {0, 1, 2, 3, 4, 10, 17, 18, 19, 20, 21, 28, 28.2, 28.3, 30, 38.2, 38.3, 40, 49, 53,
           54, 55, 56, 57, 58, 59, 61, 61.1, 64, 80, 90, 91, 92, 93, 94}
KNOWN_M = {0, 1, 2, 3, 5, 6, 7, 8, 9, 30, 100}
WORD = re.compile(r"([A-Z])\s*([-+]?(?:\d+\.?\d*|\.\d+))")


class SimMill:
    def __init__(self, speed=1.0, homed=False):
        self.speed = speed  # >1 runs motion faster than real time (tests)
        self.master, self._slave = pty.openpty()
        self.path = os.ttyname(self._slave)
        self.lock = threading.RLock()
        self.s = {"mpox": 0.0, "mpoy": 0.0, "mpoz": 0.0, "mpoa": 0.0, "unit": 1, "stat": 1,
                  "coor": 2, "momo": 4, "dist": 0, "home": 1 if homed else 0, "mots": 0, "plan": 0,
                  "line": 0, "path": 2, "frmo": 1, "prbe": 0, "safe": 0, "estp": 0, "spc": 0,
                  "hold": 0, "macs": 1, "cycs": 0, "sps": 0, "feed": 0, "mark": 0}
        self.g55 = {"x": 10.0, "y": 10.0, "z": -35.0}
        self.surface_z = -40.0   # machine Z where the tool touches the material (None = nothing)
        self.fields = list(DEFAULT_FIELDS)
        self.planner = collections.deque()
        self.rx = collections.deque()
        self.received = []          # every line and real-time byte we got, for tests
        self.feed = 0.0
        self.pressed = self.unacked = False
        self.stuck_hold = False
        self.saf = 1                # firmware interlock setting
        self.lid = False
        self._kill = threading.Event()
        self._holding = threading.Event()
        self._busy = False
        self._ended = False
        self._closing = threading.Event()
        for target in (self._reader, self._parser, self._executor):
            threading.Thread(target=target, daemon=True).start()

    # ------------------------------------------------------------------ output
    def _out(self, obj):
        try:
            os.write(self.master, (json.dumps(obj, separators=(",", ":")) + "\n").encode())
        except OSError:
            pass

    def _view(self):
        s = dict(self.s)
        for a in "xyz":
            s["ofs" + a] = s["g55" + a] = self.g55[a]
            s["pos" + a] = round(s["mpo" + a] - (self.g55[a] if s["coor"] == 2 else 0), 5)
        return s

    def _report(self, **changes):
        with self.lock:
            self.s.update(changes)
            v = self._view()
            self._out({"sr": {k: v[k] for k in list(changes) + ["posx", "posy", "posz"]
                              if k in self.fields and k in v}})

    def _reply(self, r, status=0, line=""):
        self._out({"r": r, "f": [1, status, len(line) + 1]})

    def close(self):
        self._closing.set()
        time.sleep(0.15)  # let the reader notice and leave select()
        for fd in (self._slave, self.master):
            try:
                os.close(fd)
            except OSError:
                pass

    # ------------------------------------------------------------------ test hooks
    def press_estop(self):
        with self.lock:
            self.pressed = self.unacked = True
            self._out({"er": {"fb": 101.14, "st": 5, "msg": "System shutdown - e-stop pressed"}})
            self._out({"er": {"fb": 101.14, "st": 207, "msg": "Kill job - Job killed by ^d"}})
            self.planner.clear()
            if self._busy:
                self._kill.set()
            self._report(stat=12, home=0, estp=3, safe=self.s["safe"] | 2, macs=7)

    def release_estop(self):
        with self.lock:
            self.pressed = False
            self._report(estp=2 if self.unacked else 0)

    def set_lid(self, open_):
        """Open or close the lid. With the interlock on, opening it cuts spindle power, which
        comes back about 5 s after it closes. Motion carries on, as on the real mill."""
        with self.lock:
            self.lid = open_
            if not self.saf:
                return
            if open_:
                self._report(safe=3, sps=0)
            else:
                self._report(safe=self.s["safe"] & ~1)
                threading.Timer(5.0 / self.speed, self._power_back).start()

    def _power_back(self):
        with self.lock:
            if not self.lid and self.saf:
                self._report(safe=self.s["safe"] & ~2)

    # ------------------------------------------------------------------ input
    def _reader(self):
        buf = b""
        while not self._closing.is_set():
            try:
                # Poll, so close() never has to close a pty another thread is blocked reading
                # (that hangs on macOS).
                if not select.select([self.master], [], [], 0.1)[0]:
                    continue
                chunk = os.read(self.master, 1024)
            except (OSError, ValueError):
                return
            for b in chunk:
                c = bytes([b])
                if c in (b"\x04", b"!", b"~"):
                    self.received.append(c.decode())
                    self._realtime(c)
                elif c == b"\n":
                    line = buf.decode().strip()
                    buf = b""
                    if line:
                        self.received.append(line)
                        self.rx.append(line)
                elif c != b"\r":
                    buf += c

    def _realtime(self, c):
        with self.lock:
            if c == b"\x04":
                if self.s["stat"] == 12:
                    if not self.s["estp"] and not self.stuck_hold:
                        self._out({"er": {"fb": 101.14, "st": 207, "msg": "Kill job - Job killed by ^d"}})
                        self._report(stat=4, macs=4, hold=0)
                    return
                self.planner.clear()
                self._holding.clear()  # a kill ends any feed hold
                if self._busy:
                    self._kill.set()
                else:
                    self._out({"er": {"fb": 101.14, "st": 207, "msg": "Kill job - Job killed by ^d"}})
                    self._report(stat=4, macs=4)
            elif c == b"!":
                if self.s["stat"] == 12:
                    self.stuck_hold = True
                    self._report(hold=10)
                elif self._busy:
                    self._holding.set()
            elif c == b"~":
                if self._holding.is_set() and self.s["stat"] != 12:
                    self._holding.clear()

    def _parser(self):
        while not self._closing.is_set():
            if not self.rx or len(self.planner) > 20:
                time.sleep(0.005)
                continue
            line = self.rx.popleft()
            try:
                if line.startswith("{"):
                    self._json(line)
                else:
                    self._gcode(line)
            except Exception as e:  # keep the simulator alive; report like the firmware
                self._reply({}, 130, line)
                self._out({"er": {"st": 130, "msg": f"sim: {e}"}})

    def _json(self, line):
        msg = json.loads(re.sub(r":t([,}])", r":true\1", line))
        key, val = next(iter(msg.items()))
        s = self._view()
        if key == "sr":
            if isinstance(val, dict):
                self.fields = [k for k, v in val.items() if v]
                return self._reply({"sr": val}, 0, line)
            return self._reply({"sr": {k: s[k] for k in self.fields if k in s}}, 0, line)
        if key == "sys":
            return self._reply({"sys": {"fb": 101.14, "fv": 0.99, "fbc": "settings_othermill_pro.h",
                                        "hp": "g2v9", "hv": "k", "id": "sim"}}, 0, line)
        if key in LIMITS:
            lo, hi = LIMITS[key]
            return self._reply({key: {"am": 1, "vm": 2600, "tn": lo, "tm": hi,
                                      "jm": 400 if key == "z" else 650}}, 0, line)
        if key == "g55":
            return self._reply({"g55": dict(self.g55)}, 0, line)
        if key == "saf":
            if val is not None:
                with self.lock:
                    self.saf = 1 if val else 0
                    if not self.saf:
                        self._report(safe=0)
                    elif self.lid:
                        self._report(safe=3, sps=0)
            return self._reply({"saf": self.saf}, 0, line)
        if key in ("prbr", "prbin"):
            return self._reply({key: val}, 0, line)
        if key in ("estp", "safe"):
            return self._reply({key: self.s[key]}, 0, line)
        if key == "estpc":
            with self.lock:
                self.unacked = False
                self._reply({"estpc": 4}, 0, line)
                self._report(estp=1 if self.pressed else 0)
            return
        if key.startswith("jog") and key[3:] in LIMITS:
            if self.s["stat"] == 12:
                return self._reply({key: val}, 205, line)
            self._reply({key: int(val)}, 0, line)
            self.planner.append(("jog", key[3:], float(val)))
            return
        self._reply({key: None}, 100, line)

    def _gcode(self, line):
        up = line.upper()
        n = re.match(r"\s*N(\d+)\s*", up)
        if n:
            self.planner.append(("line", int(n.group(1))))
            up = up[n.end():]
        if self.s["stat"] == 12:
            if up.strip() == "M30" and not self.s["estp"] and not self.stuck_hold:
                self._reply({}, 0, line)
                self._report(stat=4, macs=4)
            else:
                self._reply({}, 205, line)
            return
        m = re.search(r"M100\s*\(\{mark:(\d+)\}\)", line)
        if m:
            self._reply({}, 0, line)
            self.planner.append(("mark", int(m.group(1))))
            return
        words = WORD.findall(up)
        g = [float(v) for k, v in words if k == "G"]
        mm = [int(float(v)) for k, v in words if k == "M"]
        vals = {k: float(v) for k, v in words if k not in "GMN"}
        if any(x not in KNOWN_G for x in g):
            return self._reply({}, 131, line)  # the firmware drops lines with codes it lacks
        if any(x not in KNOWN_M for x in mm):
            return self._reply({}, 132, line)
        if "F" in vals:
            self.feed = vals["F"]
        if 10 in g and vals.get("L") == 20 and vals.get("P") == 2:
            for a in "xyz":
                if a.upper() in vals:
                    self.g55[a] = self.s["mpo" + a] - vals[a.upper()]
            return self._reply({}, 0, line)
        if 28.3 in g:
            with self.lock:
                self._true = {a: self.s["mpo" + a] for a in "xyz"}  # where the head really is
                for a in "xyz":
                    if a.upper() in vals:
                        self.s["mpo" + a] = vals[a.upper()]
            return self._reply({}, 0, line)
        if 28.2 in g:
            self._reply({}, 0, line)
            self.planner.append(("home",))
            while self.planner or self._busy:  # the firmware reads nothing more until homed
                time.sleep(0.01)
            return
        if 38.2 in g or 38.3 in g:
            if "Z" not in vals or not self.feed:
                return self._reply({}, 142, line)
            self.planner.append(("probe", vals["Z"] + self.g55["z"], self.feed))
            return self._reply({}, 0, line)
        motion = next((int(x) for x in g if x in (0, 1, 2, 3)), None)
        if motion is not None:
            self.s["momo"] = motion
        if 94 in g and "F" not in vals and self.s["momo"] in (1, 2, 3):
            return self._reply({}, 142, line)  # "feed rate missing", as the firmware does
        machine = 53 in g
        axes = {a: vals[a.upper()] for a in "xyz" if a.upper() in vals}
        if axes and self.s["momo"] in (0, 1, 2, 3):
            target = {a: (v if machine else v + self.g55[a]) for a, v in axes.items()}
            rate = RAPID if self.s["momo"] == 0 else (self.feed or 0)
            if not rate:
                return self._reply({}, 142, line)
            self.planner.append(("move", target, rate))
        for code in mm:
            if code == 3:
                self.planner.append(("spindle", vals.get("S", 16500)))
            elif code == 5:
                self.planner.append(("spindle", 0))
            elif code in (2, 30):
                self.planner.append(("end",))
        self._reply({}, 0, line)

    # ------------------------------------------------------------------ motion
    def _executor(self):
        while not self._closing.is_set():
            if not self.planner:
                if self._busy:
                    self._busy = False
                    with self.lock:
                        if self.s["stat"] not in (12,):
                            self._report(stat=4 if self._ended else 3, mots=0, macs=3, cycs=0, feed=0)
                time.sleep(0.005)
                continue
            item = self.planner.popleft()
            self._busy = True
            self._ended = False
            kind = item[0]
            if kind == "mark":
                self._report(mark=item[1])
            elif kind == "line":
                self._report(line=item[1])
            elif kind == "spindle":
                if item[1] and self.s["safe"] & 3:
                    continue  # the interlock blocks the spindle
                self._report(sps=item[1])
            elif kind == "end":
                self._ended = True
                self._report(sps=0)
            elif kind == "move":
                self._report(stat=5, mots=1, macs=5, cycs=1)
                self._move(item[1], item[2])
            elif kind == "jog":
                self._report(stat=10, mots=1, macs=5, cycs=4)
                if self._move({item[1]: item[2]}, JOG_START, ramp=True):
                    self._out({"jog": 0})
                    self._report(stat=3, macs=3, cycs=0, mots=0)
                    self._busy = bool(self.planner)
            elif kind == "home":
                self._home()
            elif kind == "probe":
                self._report(stat=5, mots=1, macs=5, cycs=1)
                surface = self.surface_z
                hit = lambda: surface is not None and self.s["mpoz"] <= surface
                self._move({"z": item[1]}, item[2], stop=hit)
                with self.lock:
                    touched = hit()
                    if touched:
                        self.s["mpoz"] = surface
                    self._out({"prb": {"e": 1 if touched else 0,
                                       **{a: self.s["mpo" + a] for a in "xyz"}}})
            if self._kill.is_set():
                self._kill.clear()
                with self.lock:
                    self.planner.clear()
                    if self.s["stat"] != 12:
                        self._out({"er": {"fb": 101.14, "st": 207, "msg": "Kill job - Job killed by ^d"}})
                        self._report(stat=4, hold=0, mots=0, macs=4)
                    if kind == "jog":
                        self._out({"jog": 0})
                self._busy = False

    def _move(self, target, rate, ramp=False, stop=None):
        """Move in a straight line at `rate` mm/min. Returns False if killed."""
        start = {a: self.s["mpo" + a] for a in "xyz"}
        end = {a: min(max(target.get(a, start[a]), LIMITS[a][0] - 2), LIMITS[a][1] + 2) for a in "xyz"}
        dist = math.dist(start.values(), end.values())
        done, last_report, v = 0.0, 0.0, rate
        while done < dist:
            if self._kill.is_set() or self.s["stat"] == 12:
                return False
            if stop and stop():
                return True
            if self._holding.is_set():
                self._report(stat=6, hold=10)
                while self._holding.is_set() and not self._kill.is_set() and self.s["stat"] != 12:
                    time.sleep(0.01)
                if self._kill.is_set() or self.s["stat"] == 12:
                    return False
                self._report(stat=5, hold=0)
            dt = 0.02
            if ramp:
                v = min(v * (1 + 0.35 * dt * 4), JOG_MAX)
            done = min(done + v / 60.0 * dt * self.speed, dist)
            f = done / dist
            with self.lock:
                for a in "xyz":
                    self.s["mpo" + a] = round(start[a] + (end[a] - start[a]) * f, 5)
            last_report += dt
            if last_report >= 0.25 / max(self.speed, 1) or done >= dist:
                last_report = 0
                self._report(feed=round(v, 2), **{"mpo" + a: self.s["mpo" + a] for a in "xyz"})
            time.sleep(dt)
        return True

    def _home(self):
        self._report(stat=9, home=0, mots=1, macs=5, cycs=2, coor=0)
        true = getattr(self, "_true", {a: 0.0 for a in "xyz"})
        for a in "zxy":
            # Search toward the switch (Z up to its top, X and Y down to 0), then set zero.
            claimed = self.s["mpo" + a]
            travel = -true[a] if a == "z" else true[a]
            target = claimed + travel if a == "z" else claimed - travel
            with self.lock:
                saved = LIMITS[a]
                LIMITS[a] = (-1000, 1000)  # positions are fake during homing
            try:
                if not self._move({a: target}, HOME_SEARCH):
                    return
            finally:
                LIMITS[a] = saved
            self.s["mpo" + a] = 0.0
        self._report(stat=3, home=1, mots=0, macs=3, cycs=0, coor=2, mpox=0.0, mpoy=0.0, mpoz=0.0)
