# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Swarf contributors
"""Driver for Othermill-family machines running g2core firmware (JSON protocol).

Firmware behaviour this driver relies on (Othermill Pro, g2core build 101):
- Line mode: each line gets one {"r":...} reply; keep at most 4 lines waiting.
- Never send a feed hold ("!") unless the machine is moving. A hold sent during an
  E-stop shutdown sticks until the mill is power-cycled.
- After an E-stop the reported position is wrong (the firmware counts a deceleration the
  motors never made) and homing is cleared. Nothing moves until the mill is homed again.
- Right after a job kill (Ctrl-D), one status report can show the move's *target* as the
  position. Position fields in reports with hold 7 or 10 are ignored.
- A G28.2 homing line is answered at once, but lines after it get no reply until homing ends.
- {"jog":0} arrives a moment before the status report that says the machine is idle.
- Swarf's Stop is a controlled stop (Ctrl-D, "kill job"). It is not an E-stop.
- The lid/window interlock only blocks the spindle; moves are allowed with it open.
  "safe" bit 1 = lid open now, bit 2 = spindle power locked out (its controller takes about
  5 s to restart after the lid closes). If the lid opens during a job the firmware holds
  and cuts spindle power; Swarf also holds, and won't resume because the spindle is off.
- "saf" (a setting) turns the firmware's interlock on (1) or off (0). On the Othermill Pro
  the lid still cuts spindle power with saf 0 (seen on a real mill), so it is wired in
  hardware too. Swarf keeps saf at 1 and doesn't let the console change it.
"""

import collections
import json
import os
import random
import re
import select
import threading
import time

from . import gcode
from .serialport import open_port

STAT_NAMES = {0: "starting", 1: "idle", 2: "alarm", 3: "idle", 4: "idle", 5: "running",
              6: "paused", 7: "probing", 8: "running", 9: "homing", 10: "jogging",
              11: "interlock", 12: "shutdown", 13: "panic"}
IDLE = {1, 3, 4}
STATUS_TEXT = {100: "unknown setting", 131: "G-code not supported", 132: "M-code not supported",
               133: "conflicting G-codes on one line", 142: "feed rate missing",
               205: "rejected: machine is shut down (E-stop)", 207: "job stopped"}
# Status-report fields Swarf asks for. "mark" reports M100 markers, so Swarf knows when queued
# motion has actually finished.
SR_FIELDS = ["mpox", "mpoy", "mpoz", "mpoa", "posx", "posy", "posz", "posa", "unit", "stat",
             "coor", "momo", "dist", "home", "mots", "plan", "line", "path", "frmo", "prbe",
             "safe", "estp", "spc", "hold", "macs", "cycs", "sps", "feed", "mark"]
# Spindle off, feed per minute, absolute, mm, path blending, XY plane, G55, and a feed
# rate so the line is valid whatever motion mode is active (status 142 otherwise).
MODE_LINE = "M05 G94 G90 G21 G64 G17 G55 F300"
KILL, FEED_HOLD, RESUME = b"\x04", b"!", b"~"
MAX_INFLIGHT = 4            # g2core "line mode": at most 4 lines waiting for replies
HEARTBEAT_TIMEOUT_S = 0.5   # hold-to-jog stops if the screen goes quiet this long
LOADING_Y = 114.5           # machine Y for the loading position (bed forward)
AXES = "xyz"
PROBE_MAX_MM = 20.0         # furthest the touch-off probe goes down
PROBE_FAST, PROBE_SLOW = 150, 25   # mm/min: find the surface, then touch it gently
PROBE_BACKOFF = 0.5         # mm to lift between the two touches
PROBE_RETRACT = 2.0         # mm above the surface after a touch-off
RPM_MIN, RPM_MAX = 8000, 26000
CONSOLE_MAX = 200           # longest console line
# Console lines that move an axis: refused until the machine is homed.
MOVES = re.compile(r"(?<![A-Z])[XYZA]\s*[-+.\d]|G\s*0*(28|38|53)\b")


class MachineError(Exception):
    """A request the machine can't or shouldn't do right now. The text is shown to the user."""


class Stopped(MachineError):
    pass


class Job:
    def __init__(self, name, check):
        self.name, self.check = name, check
        self.lines = check["lines"]
        self.sent = self.acked = 0
        self.state = "loaded"   # loaded, running, paused, done, stopped, failed
        self.error = ""
        self.started = self.finished = None

    def summary(self):
        elapsed = ((self.finished or time.time()) - self.started) if self.started else 0
        return {"name": self.name, "state": self.state, "error": self.error,
                "total": len(self.lines), "sent": self.sent, "done": self.acked,
                "elapsed_s": round(elapsed, 1), "estimate_s": self.check["estimate_s"],
                "bounds": self.check["bounds"], "warnings": self.check["warnings"]}


class G2Core:
    @property
    def message(self):
        return self._message

    @message.setter
    def message(self, text):
        # Count every message, so the screen shows a repeated one (setting X Y twice) again.
        self._message = text
        self.message_seq = getattr(self, "message_seq", 0) + 1

    def __init__(self, path, log_path=None):
        self.path = path
        self.fd = None
        self.connected = False
        self.lock = threading.RLock()
        self.cv = threading.Condition(self.lock)
        self.state = {}         # merged status reports
        self.limits = {}        # axis -> {"min", "max", "jog_max"} from the machine
        self.last_probe = None  # the latest {"prb":...} report
        self.info = {}          # firmware build etc.
        self.inflight = collections.deque()
        self.activity = None    # None, homing, move, jog, jog-hold, job, recovering
        self.message = ""
        self.position_trusted = False
        self.job = None
        self.lid_paused = False        # the running job was held because the lid opened
        self.version = 0        # bumps on every change, for the screen
        self.recent = collections.deque(maxlen=200)
        self._estops = 0
        self._kills = 0
        self._buf = b""
        self._closing = threading.Event()
        self._heartbeat = 0.0
        self._action = threading.Lock()
        self._jog_done = threading.Event()
        self._rekill_until = 0.0
        self._job_stop = threading.Event()
        self._log = open(log_path, "a") if log_path else None
        self._t0 = time.monotonic()

    # ------------------------------------------------------------------ connection
    def connect(self):
        self.fd = open_port(self.path)
        self.connected = True
        self._note("--", f"connected to {self.path}")
        threading.Thread(target=self._reader, daemon=True, name="g2core-reader").start()
        threading.Thread(target=self._watchdog, daemon=True, name="g2core-watchdog").start()
        time.sleep(0.3)  # let any partial line from before we opened arrive and be dropped
        fields = ",".join(f'"{f}":t' for f in SR_FIELDS)
        self.request('{"sr":{%s}}' % fields)
        self.request('{"sr":null}')
        sys_info = self.request('{"sys":null}').get("sys", {})
        self.info = {k: sys_info.get(k) for k in ("fb", "fv", "fbc", "hp", "hv")}
        try:
            self.info["saf"] = self.request('{"saf":null}').get("saf")
        except MachineError:
            self.info["saf"] = None  # firmware without the setting
        for axis in AXES:
            a = self.request('{"%s":null}' % axis).get(axis, {})
            self.limits[axis] = {"min": a.get("tn"), "max": a.get("tm"), "jog_max": a.get("jm")}
        with self.cv:
            self.position_trusted = self.state.get("home") == 1 and not self.state.get("estp")
            self._bump()

    def disconnect(self):
        self._closing.set()
        with self.cv:
            self.connected = False
            self._bump()
        if self.fd is not None:
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = None
        if self._log:
            self._log.close()
            self._log = None

    # ------------------------------------------------------------------ low level
    def _note(self, direction, text):
        line = f"{time.monotonic() - self._t0:9.3f} {direction} {text}"
        if self._log:
            self._log.write(line + "\n")
            self._log.flush()
        if not (direction == "<<" and text.startswith('{"sr"')):
            self.recent.append(line)

    def _bump(self):
        self.version += 1
        self.cv.notify_all()

    def _write(self, data):
        if self.fd is None:
            raise MachineError("Not connected.")
        try:
            os.write(self.fd, data)
        except OSError as e:
            self._lost(e)
            raise MachineError("Lost the USB connection.")

    def _realtime(self, byte):
        self._note(">>", {KILL: "^d (stop)", FEED_HOLD: "! (pause)", RESUME: "~ (resume)"}[byte])
        self._write(byte)

    def _send(self, line, job=False, timeout=30):
        """Queue one line, waiting while 4 lines are already waiting for replies."""
        m = re.match(r'\{"([^"]+)"', line)
        key = m.group(1) if m else None
        entry = {"line": line, "key": key, "job": job, "done": threading.Event(),
                 "reply": None, "status": None}
        kills = self._kills
        with self.cv:
            end = time.monotonic() + timeout
            while len(self.inflight) >= MAX_INFLIGHT:
                if self._kills != kills:
                    raise Stopped("Stopped.")
                if not self.connected or time.monotonic() > end:
                    raise MachineError("The mill stopped answering.")
                self.cv.wait(0.2)
            self.inflight.append(entry)
        self._note(">>", line)
        self._write((line + "\n").encode())
        return entry

    def request(self, line, timeout=5):
        """Send a JSON command and return its reply ("r" contents). Raises on error status."""
        entry = self._send(line)
        if not entry["done"].wait(timeout):
            raise MachineError(f"No reply to {line}")
        if entry["status"]:
            raise MachineError(f"Mill refused {line}: {self._status_text(entry['status'])}")
        return entry["reply"] or {}

    @staticmethod
    def _status_text(status):
        return f"status {status} ({STATUS_TEXT.get(status, 'error')})"

    def _reader(self):
        while not self._closing.is_set():
            fd = self.fd
            if fd is None:
                return
            try:
                ready = select.select([fd], [], [], 0.2)[0]
                if not ready:
                    continue
                chunk = os.read(fd, 4096)
            except BlockingIOError:
                continue
            except OSError as e:
                if not self._closing.is_set():
                    self._lost(e)
                return
            if not chunk:
                self._lost("port closed")
                return
            self._buf += chunk
            while b"\n" in self._buf:
                raw, self._buf = self._buf.split(b"\n", 1)
                text = raw.decode("utf-8", "replace").strip()
                if text and text != '{"sr":{}}':
                    self._handle(text)

    def _lost(self, why):
        with self.cv:
            if not self.connected:
                return
            self.connected = False
            self.position_trusted = False
            self.message = "Lost the USB connection. Reconnect, then home before moving."
            for entry in self.inflight:
                entry["done"].set()
            self.inflight.clear()
            if self.job and self.job.state in ("running", "paused"):
                self.job.state, self.job.error = "failed", "USB connection lost"
            self.activity = None
            self._bump()
        self._note("!!", f"connection lost: {why}")

    def _handle(self, text):
        self._note("<<", text)
        try:
            msg = json.loads(text)
        except json.JSONDecodeError:
            return  # e.g. the cut-off line we sometimes get right after opening the port
        if not isinstance(msg, dict):
            return
        with self.cv:
            if "r" in msg:
                self._on_reply(msg)
            if isinstance(msg.get("sr"), dict):
                self._merge_status(msg["sr"])
            if isinstance(msg.get("er"), dict):
                self._on_error_report(msg["er"])
            if isinstance(msg.get("prb"), dict):
                self.last_probe = msg["prb"]
            if "jog" in msg:
                self._jog_done.set()
                if self.activity == "jog-hold":
                    pass  # jog_stop() tidies up
                elif self.activity == "jog":
                    self.activity = None
            self._bump()

    def _merge_status(self, sr):
        if sr.get("hold") in (7, 10):
            # Right after a kill this report can carry the move's target as the position.
            sr = {k: v for k, v in sr.items() if not k.startswith(("mpo", "pos"))}
        was_open = self.state.get("safe", 0) & 1
        was_spinning = self.state.get("sps", 0)
        self.state.update(sr)
        if self.state.get("safe", 0) & 1 and not was_open:
            self._lid_opened(was_spinning)
        if sr.get("home") == 0 or sr.get("estp"):
            self.position_trusted = False

    def _on_reply(self, msg):
        r = msg.get("r")
        f = msg.get("f")
        status = f[1] if isinstance(f, list) and len(f) > 1 else 0
        entry = None
        if isinstance(r, dict) and r:
            key = next(iter(r))
            entry = next((e for e in self.inflight if e["key"] == key), None)
        if entry is None:
            entry = next((e for e in self.inflight if e["key"] is None), None)
        if entry is None and self.inflight:
            entry = self.inflight[0]
        if entry is not None:
            self.inflight.remove(entry)
            entry["reply"], entry["status"] = r, status
            entry["done"].set()
            if entry["job"] and self.job:
                self.job.acked += 1
        if isinstance(r, dict):
            sr = r.get("sr")
            if isinstance(sr, dict) and not all(isinstance(v, bool) for v in sr.values()):
                self._merge_status(sr)  # (a reply to setting the report fields is all true/false)
            for k in ("estp", "safe"):
                if k in r and not isinstance(r[k], dict):
                    self.state[k] = r[k]
        if status and entry is not None and entry["key"] is None and self.activity == "job":
            self._fail_job(f"The mill rejected line '{entry['line']}': {self._status_text(status)}")

    def _lid_opened(self, was_spinning):
        """Lid opened. The firmware cuts spindle power; make sure nothing keeps feeding, and
        that the spindle doesn't start again by itself when the lid closes."""
        s = self.state
        if s.get("estp") or s.get("stat") == 12:
            return  # never send a hold during an E-stop shutdown
        if self.activity == "job" and self.job and self.job.state in ("running", "paused"):
            self.job.state = "paused"
            self.lid_paused = True
            self.message = ("The lid opened, so the job is paused and the spindle is off. "
                            "Press Stop: a job can't carry on without its spindle.")
            if s.get("stat") in (5, 8):
                self._realtime(FEED_HOLD)
        elif (was_spinning or s.get("sps")) and not self.activity:
            self.message = "The lid opened, so the spindle was turned off."
            threading.Thread(target=self._quiet_send, args=("M5",), daemon=True).start()

    def _quiet_send(self, line):
        try:
            self._send(line)
        except MachineError:
            pass

    def _on_error_report(self, er):
        st = er.get("st")
        if st == 5:  # E-stop
            self._estops += 1
            self.position_trusted = False
            # The status report saying so comes a moment later; don't send anything meanwhile.
            self.state["estp"] = self.state.get("estp") or 1
            self.message = "E-stop pressed. Release it, then home the machine before moving."
            if self.job and self.job.state in ("running", "paused"):
                self.job.state, self.job.error = "stopped", "E-stop pressed"
                self.job.finished = time.time()
                self._job_stop.set()
            self.activity = None
            self._flush_inflight()
        elif st == 207:  # job killed (our Stop, or the firmware after an E-stop)
            self._kills += 1
            self._flush_inflight()

    def _flush_inflight(self):
        for entry in self.inflight:
            entry["status"] = entry["status"] or 207
            entry["done"].set()
        self.inflight.clear()

    def _fail_job(self, why):
        self.message = why
        if self.job and self.job.state in ("running", "paused"):
            self.job.state, self.job.error = "failed", why
            self.job.finished = time.time()
        self._job_stop.set()
        threading.Thread(target=self._kill_and_tidy, daemon=True).start()

    def _watchdog(self):
        while not self._closing.is_set():
            time.sleep(0.1)
            with self.cv:
                stale = (self.activity == "jog-hold"
                         and time.monotonic() - self._heartbeat > HEARTBEAT_TIMEOUT_S)
                rekill = (time.monotonic() < self._rekill_until
                          and self.state.get("stat") in (5, 8, 10) and not self.state.get("estp"))
            if stale:
                self.message = "Jog stopped: lost contact with the screen."
                self.jog_stop()
            if rekill and self.connected:
                self._note("!!", "motion after stop: stopping again")
                self._realtime(KILL)

    # ------------------------------------------------------------------ helpers
    def _wait(self, pred, timeout, what):
        estops, kills = self._estops, self._kills
        with self.cv:
            end = time.monotonic() + timeout
            while not pred(self.state):
                if self._estops != estops:
                    raise Stopped("E-stop pressed.")
                if self._kills != kills:
                    raise Stopped("Stopped.")
                if not self.connected:
                    raise MachineError("Lost the USB connection.")
                left = end - time.monotonic()
                if left <= 0:
                    raise MachineError(f"Timed out waiting for {what}.")
                self.cv.wait(min(left, 0.2))

    def _mark(self):
        n = random.randint(1, 2_000_000_000)
        self._send(f"M100({{mark:{n}}})")
        return n

    def _wait_mark(self, n, timeout, what):
        self._wait(lambda s: s.get("mark") == n and s.get("stat") in IDLE, timeout, what)

    def _require_idle(self, homed=True):
        s = self.state
        if not self.connected:
            raise MachineError("Not connected.")
        if self.activity:
            raise MachineError(f"Busy ({self.activity}). Stop it first.")
        if s.get("estp"):
            raise MachineError("E-stop is pressed or not cleared. Release it, then home.")
        if s.get("stat") not in IDLE:
            raise MachineError(f"Machine is {STAT_NAMES.get(s.get('stat'), 'busy')}.")
        if homed and not self.position_trusted:
            raise MachineError("Home the machine first.")

    def _run_action(self, name, fn):
        """Run a long action in the background; the screen follows progress via state."""
        if not self._action.acquire(blocking=False):
            raise MachineError("Another action is running.")
        with self.cv:
            self.activity = name
            self.message = ""
            self._bump()

        def runner():
            try:
                fn()
            except MachineError as e:
                with self.cv:
                    if not (isinstance(e, Stopped) and self.message):
                        self.message = str(e)
            finally:
                with self.cv:
                    if self.activity == name:
                        self.activity = None
                    self._bump()
                self._action.release()
        threading.Thread(target=runner, daemon=True, name=f"action-{name}").start()

    def _kill_and_tidy(self):
        """Controlled stop (Ctrl-D), then reset the modal state for the next command."""
        if self.state.get("estp") or self.state.get("stat") == 12:
            return  # the mill has already stopped itself; sending more would not help
        self._rekill_until = time.monotonic() + 2.0
        self._realtime(KILL)
        try:
            self._wait(lambda s: s.get("stat") not in (5, 8, 10), 5, "the mill to stop")
        except Stopped:
            pass
        except MachineError as e:
            self.message = str(e)
        time.sleep(0.2)
        with self.cv:
            self._flush_inflight()
        try:
            for line in ("M30", MODE_LINE):
                self._send(line)
        except MachineError:
            pass

    # ------------------------------------------------------------------ actions
    def home(self):
        with self.cv:
            s = self.state
            if not self.connected:
                raise MachineError("Not connected.")
            if self.activity:
                raise MachineError(f"Busy ({self.activity}). Stop it first.")
            if s.get("estp", 0) & 1:
                raise MachineError("The E-stop button is still pressed. Release it first.")
            if s.get("stat") == 12 and s.get("hold"):
                raise MachineError("The mill is stuck paused in shutdown. Power-cycle it, then home.")

        def do_home():
            self._recover_shutdown()
            for line in (MODE_LINE, "M30", "G28.3 X147 Y120.5 Z-61.5", "G28.2 Z0 X0 Y0"):
                self._send(line)
            n = self._mark()
            self._wait(lambda s: s.get("mark") == n and s.get("home") == 1
                       and s.get("stat") in IDLE, 180, "homing to finish")
            with self.cv:
                self.position_trusted = True
                self.message = "Homed."
        self._run_action("homing", do_home)

    def _recover_shutdown(self):
        """Clear a past E-stop: acknowledge it, then get out of shutdown (stat 12)."""
        if self.state.get("estp"):
            self.request('{"estpc":""}')
            self._wait(lambda s: not s.get("estp"), 10, "the E-stop to clear")
        if self.state.get("stat") == 12:
            self._send("M30")
            try:
                self._wait(lambda s: s.get("stat") != 12, 3, "shutdown to clear")
                return
            except MachineError:
                pass
            self._realtime(KILL)
            try:
                self._wait(lambda s: s.get("stat") != 12, 3, "shutdown to clear")
            except Stopped:
                pass
            except MachineError:
                raise MachineError("The mill stays shut down. Power-cycle it, then home.")

    def go_loading(self):
        self._require_idle()
        x = self.state.get("mpox", 0)
        self._run_action("move", lambda: self._g53_moves(["G53G00Z0", f"G53G00X{x:.3f}Y{LOADING_Y:.3f}"]))

    def go_origin(self):
        self._require_idle()
        self._run_action("move", lambda: self._g53_moves(["G53G00Z0", "G53G00X0.000Y0.000"]))

    def _g53_moves(self, lines):
        self._send(MODE_LINE)
        for line in lines:
            self._send(line)
        n = self._mark()
        self._wait_mark(n, 60, "the move to finish")

    def set_origin(self, axes):
        """Make the current position the job's origin (G55 zero) for the given axes."""
        axes = [a.lower() for a in axes if a.lower() in AXES]
        if not axes:
            raise MachineError("Pick at least one axis.")
        with self.cv:
            self._require_idle()
        self._send("G10 L20 P2 " + " ".join(f"{a.upper()}0" for a in axes))
        self.request('{"sr":null}')
        where = ", ".join(f"{a.upper()} {self.state.get('mpo' + a, 0):.3f}" for a in axes)
        self.message = (f"{' '.join(a.upper() for a in axes)} zero set here "
                        f"(machine {where} mm). The + in the Mill view marks it.")

    def probe_z(self, max_mm=PROBE_MAX_MM):
        """Lower the tool until it touches the material (or bed), then set Z zero there.

        The firmware stops the move the moment the tool closes the probe circuit (G38.3).
        It probes twice: quickly to find the surface, then slowly for an accurate touch.
        The spindle stays off.
        """
        self._require_idle()
        lim = self.limits.get("z") or {}
        room = self.state.get("mpoz", 0) - ((lim.get("min") or -60) + 0.5)
        dist = min(float(max_mm), room)
        if dist < 1:
            raise MachineError("Not enough room below the tool to probe. Raise Z first.")
        self._run_action("probe", lambda: self._probe_z(dist))

    def _probe_touch(self, target_work, feed, what):
        """One probing move down to target_work (work Z). Returns True if it touched."""
        before = self._estops, self._kills
        self.last_probe = None
        target_machine = self.state["mpoz"] - (self.state["posz"] - target_work)
        self._send(f"G38.3 Z{target_work:.3f} F{feed}")
        n = self._mark()
        self._wait_mark(n, abs(self.state["posz"] - target_work) / feed * 60 + 15, what)
        if (self._estops, self._kills) != before:
            raise Stopped("Stopped.")
        # Stopping short of the target means it touched. Don't rely on the report alone:
        # how this firmware fills in "e" hasn't been checked on every build.
        short = self.state["mpoz"] > target_machine + 0.02
        return short or (self.last_probe or {}).get("e") == 1

    def _probe_z(self, dist):
        for setting in ('{"prbr":true}', '{"prbin":5}'):
            try:
                self.request(setting)  # probe reports on; probe input 5 (the tool/bed circuit)
            except MachineError:
                pass
        self._send(MODE_LINE)
        start = self.state["posz"]
        if not self._probe_touch(start - dist, PROBE_FAST, "the probe to touch"):
            self._send(f"G0 Z{start:.3f}")
            self._wait_mark(self._mark(), 30, "the tool to lift")
            raise MachineError(f"The tool went down {dist:.1f} mm without touching anything. "
                               "Check the probe clip is on the copper, and start closer.")
        touched = self.state["posz"]
        self._send(f"G0 Z{touched + PROBE_BACKOFF:.3f}")
        if not self._probe_touch(touched - 1.0, PROBE_SLOW, "the slow touch"):
            raise MachineError("The second, slow touch didn't find the surface. Nothing was set.")
        self._send("G10 L20 P2 Z0")
        self._send(f"G0 Z{PROBE_RETRACT:.3f}")
        self._wait_mark(self._mark(), 30, "the tool to lift")
        self.message = (f"Z zero set where the tool touched (machine Z "
                        f"{self.state['mpoz'] - PROBE_RETRACT:.3f} mm).")

    def jog_start(self, axis, direction):
        """Hold-to-jog: head for the end of travel until jog_stop() or the heartbeat stops."""
        axis = axis.lower()
        with self.cv:
            self._require_idle()
            lim = self.limits[axis]
            target = lim["max"] if direction > 0 else lim["min"]
            self.activity = "jog-hold"
            self._heartbeat = time.monotonic()
            self._jog_done.clear()
            self._bump()
        try:
            self.request('{"jog%s":%s}' % (axis, _num(target)))
        except MachineError:
            with self.cv:
                self.activity = None
            raise

    def jog_beat(self):
        self._heartbeat = time.monotonic()

    def jog_stop(self):
        with self.cv:
            if self.activity != "jog-hold":
                return
        if not (self.state.get("estp") or self.state.get("stat") == 12):
            self._realtime(KILL)
            self._jog_done.wait(2.0)
            time.sleep(0.1)
            with self.cv:
                self._flush_inflight()
            try:
                for line in ("M30", MODE_LINE):
                    self._send(line)
            except MachineError:
                pass
        with self.cv:
            self.activity = None
            self._bump()

    def jog_step(self, axis, delta_mm):
        axis = axis.lower()
        with self.cv:
            self._require_idle()
            lim = self.limits[axis]
            cur = self.state.get("mpo" + axis, 0.0)
            target = min(max(cur + delta_mm, lim["min"]), lim["max"])
            if abs(target - cur) < 1e-4:
                raise MachineError(f"{axis.upper()} is already at the end of its travel.")
            self.activity = "jog"
            self._jog_done.clear()
            self._bump()
        try:
            self.request('{"jog%s":%s}' % (axis, _num(target)))
            self._jog_done.wait(abs(target - cur) / 3.0 + 5)
            # {"jog":0} arrives a moment before the status report says idle again.
            self._wait(lambda s: s.get("stat") in IDLE, 2, "the jog to finish")
        finally:
            with self.cv:
                if self.activity == "jog":
                    self.activity = None
                self._bump()

    def stop(self):
        """Swarf's Stop button: a controlled stop. Never sends anything during an E-stop."""
        with self.cv:
            act = self.activity
            if self.state.get("estp") or self.state.get("stat") == 12:
                self.message = "The mill is already stopped by its E-stop."
                return
        if act == "jog-hold":
            self.jog_stop()
            return
        if act == "job":
            self._job_stop.set()
            self.lid_paused = False
            if self.job:
                self.job.state, self.job.finished = "stopped", time.time()
        if act or self.state.get("stat") in (5, 6, 8, 9, 10):
            self.message = "Stopped."
            self._kill_and_tidy()

    # ------------------------------------------------------------------ spindle and console
    def _line(self, line, timeout=10):
        """Send one line and wait for its reply. Returns (reply, status)."""
        entry = self._send(line)
        if not entry["done"].wait(timeout):
            raise MachineError(f"No reply to {line}")
        return entry["reply"] or {}, entry["status"] or 0

    def _spindle_allowed(self):
        safe = self.state.get("safe", 0)
        if safe & 3:
            raise MachineError("Close the lid: the spindle won't run with it open"
                               + (", and its power takes about 5 s to come back." if safe & 2 else "."))

    def spindle_on(self, rpm):
        try:
            rpm = int(rpm)
        except (TypeError, ValueError):
            raise MachineError("Enter the spindle speed in rpm.")
        if not RPM_MIN <= rpm <= RPM_MAX:
            raise MachineError(f"Spindle speed must be {RPM_MIN} to {RPM_MAX} rpm.")
        with self.cv:
            self._require_idle(homed=False)
            self._spindle_allowed()
        _, status = self._line(f"M3 S{rpm}")
        if status:
            raise MachineError(f"Mill refused the spindle: {self._status_text(status)}")
        self.message = f"Spindle on at {rpm} rpm."

    def spindle_off(self):
        with self.cv:
            if not self.connected:
                raise MachineError("Not connected.")
            if self.activity == "job":
                raise MachineError("A job is running: use Stop.")
            if self.state.get("estp") or self.state.get("stat") == 12:
                raise MachineError("The E-stop has already cut the spindle.")
        self._line("M5")
        self.message = "Spindle off."

    def console(self, text):
        """Send one line typed in the console and return the mill's reply."""
        line = str(text).strip()
        if not line:
            raise MachineError("Type a G-code line or a {JSON} command.")
        if len(line) > CONSOLE_MAX or any(ord(c) < 32 or ord(c) > 126 for c in line):
            raise MachineError(f"Send one line of plain text, at most {CONSOLE_MAX} characters.")
        if line[0] in "!~%$":
            raise MachineError("Use the Pause, Resume and Stop buttons instead of !, ~ and %. "
                               'For settings, send JSON such as {"saf":null}.')
        query = re.fullmatch(r'\{\s*"[A-Za-z0-9]+"\s*:\s*(null|"")\s*\}', line)
        if not query:
            up = re.sub(r"\(.*?\)|;.*", "", line.upper())
            with self.cv:
                self._require_idle(homed=False)
                if not line.startswith("{"):
                    if MOVES.search(up) and not self.position_trusted:
                        raise MachineError("Home the machine before moving it from the console.")
                    if re.search(r"M0*4(?!\d)", up):
                        raise MachineError("This spindle only turns one way: use M3.")
                    if re.search(r"M0*3(?!\d)", up):
                        self._spindle_allowed()
                elif re.search(r'"saf"\s*:', line):
                    raise MachineError("The lid interlock stays on.")
        reply, status = self._line(line)
        return {"reply": reply, "status": status,
                "status_text": self._status_text(status) if status else "ok"}

    def enable_firmware_interlock(self):
        """Turn the firmware's lid interlock back on if something left it off."""
        with self.cv:
            self._require_idle(homed=False)
        reply = self.request('{"saf":1}')
        self.info["saf"] = reply.get("saf", 1)
        with self.cv:
            self.message = "The mill's lid interlock was off, so Swarf turned it back on."
            self._bump()

    def pause(self):
        with self.cv:
            if self.activity != "job" or self.state.get("stat") != 5:
                raise MachineError("Nothing is running to pause.")
            if self.state.get("estp") or self.state.get("stat") == 12:
                raise MachineError("The mill is stopped by its E-stop.")
            if self.job:
                self.job.state = "paused"
        self._realtime(FEED_HOLD)

    def resume(self):
        with self.cv:
            if self.activity != "job" or not self.state.get("hold"):
                raise MachineError("Nothing is paused.")
            if self.state.get("estp") or self.state.get("stat") == 12:
                raise MachineError("The mill is stopped by its E-stop.")
            if self.lid_paused:
                raise MachineError("The lid opened and the spindle stopped, so this job can't "
                                   "carry on. Press Stop, then run it again.")
            if self.job:
                self.job.state = "running"
        self._realtime(RESUME)

    # ------------------------------------------------------------------ jobs
    def load_job(self, name, text):
        check = gcode.check(text)
        with self.cv:
            if self.activity == "job":
                raise MachineError("A job is running.")
            self.job = Job(name, check) if not check["errors"] else None
            self._bump()
        return check

    def run_job(self):
        with self.cv:
            self._require_idle()
            job = self.job
            if not job or job.state not in ("loaded", "done", "stopped", "failed"):
                raise MachineError("Load a G-code file first.")
        offset = self.request('{"g55":null}').get("g55", {})
        problems = gcode.travel_problems(job.check["bounds"], offset, self.limits)
        if problems:
            raise MachineError("The job doesn't fit: " + "; ".join(problems))
        if job.check["uses_spindle"]:
            self._spindle_allowed()
        self.lid_paused = False
        job.sent = job.acked = 0
        job.state, job.error, job.started, job.finished = "running", "", time.time(), None
        self._job_stop.clear()

        def stream():
            self._send(MODE_LINE)
            for i, line in enumerate(job.lines, 1):
                if self._job_stop.is_set():
                    return
                # Line numbers let status reports say which line the mill is cutting.
                self._send(f"N{i} {line}", job=True, timeout=600)
                job.sent += 1
            n = self._mark()
            while not self._job_stop.is_set():
                try:
                    self._wait_mark(n, 3600, "the job to finish")
                    break
                except Stopped:
                    return
            if job.state == "running":
                job.state, job.finished = "done", time.time()
                self.message = f"Job finished: {job.name}"
        self._run_action("job", stream)

    # ------------------------------------------------------------------ for the screen
    def snapshot(self):
        with self.cv:
            s = self.state
            return {
                "version": self.version, "connected": self.connected, "port": self.path,
                "stat": s.get("stat"), "stat_name": STAT_NAMES.get(s.get("stat"), "unknown"),
                "homed": bool(self.position_trusted), "estop": s.get("estp", 0),
                "lid_open": bool(s.get("safe", 0) & 1), "hold": s.get("hold", 0),
                "spindle_locked": bool(s.get("safe", 0) & 2),
                "lid_paused": self.lid_paused,
                "machine": {a: s.get("mpo" + a) for a in AXES},
                "work": {a: s.get("pos" + a) for a in AXES},
                "coord": {1: "G54", 2: "G55"}.get(s.get("coor"), "machine"),
                "feed": s.get("feed"), "spindle": s.get("sps"),
                "activity": self.activity, "message": self.message, "message_seq": self.message_seq,
                "limits": self.limits, "info": self.info,
                "job": dict(self.job.summary(), line=s.get("line", 0)) if self.job else None,
                "log": list(self.recent)[-40:],
            }


def _num(v):
    return f"{v:.5f}".rstrip("0").rstrip(".")
