# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Swarf contributors
"""Swarf's local web server: one background service owns the mill's USB port, and the
browser screen talks to it.

Security: it listens on this computer only (127.0.0.1), and it refuses commands from any
other web page (Origin check plus a JSON-only API), so a website you visit can't move
the mill.
"""

import argparse
import json
import mimetypes
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import serialport
from .g2core import G2Core, MachineError

WEB = Path(__file__).resolve().parent / "web"
MAX_UPLOAD = 20 * 1024 * 1024


class App:
    """Holds the one machine connection the screens share."""

    def __init__(self, log_dir=None):
        self.machine = None
        self.sim = None
        self.log_dir = Path(log_dir) if log_dir else None
        self.lock = threading.Lock()

    def connect(self, port):
        with self.lock:
            self.disconnect()
            log = None
            if self.log_dir:
                self.log_dir.mkdir(parents=True, exist_ok=True)
                log = self.log_dir / f"swarf-{datetime.now():%Y%m%d-%H%M%S}.log"
            if port != "sim" and not port.startswith("/dev/"):
                raise MachineError("Pick a serial port from the list.")
            if port == "sim":
                from .sim import SimMill
                self.sim = SimMill(speed=1.0)
                port = self.sim.path
            m = G2Core(port, log_path=log)
            try:
                m.connect()
            except serialport.PortError as e:
                m.disconnect()
                raise MachineError(str(e)) from e
            except MachineError as e:
                m.disconnect()
                raise MachineError(f"Connected to {port}, but it didn't answer like a g2core "
                                   f"machine ({e}).") from e
            except Exception:
                m.disconnect()
                raise
            self.machine = m

    def disconnect(self):
        if self.machine:
            try:
                self.machine.stop()
            except MachineError:
                pass
            self.machine.disconnect()
            self.machine = None
        if self.sim:
            self.sim.close()
            self.sim = None

    def need(self):
        if not self.machine or not self.machine.connected:
            raise MachineError("Not connected.")
        return self.machine

    def snapshot(self):
        if not self.machine:
            return {"connected": False, "version": 0, "sim": False}
        snap = self.machine.snapshot()
        snap["sim"] = self.sim is not None
        return snap


def make_handler(app, port):
    allowed_origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}

    def axis_of(body):
        axis = str(body.get("axis", "")).lower()
        if axis not in ("x", "y", "z"):
            raise MachineError("Unknown axis.")
        return axis

    routes = {
        "/api/connect": lambda b: app.connect(str(b.get("port", ""))),
        "/api/disconnect": lambda b: app.disconnect(),
        "/api/home": lambda b: app.need().home(),
        "/api/loading": lambda b: app.need().go_loading(),
        "/api/origin": lambda b: app.need().go_origin(),
        "/api/set-origin": lambda b: app.need().set_origin(str(b.get("axes", ""))),
        "/api/probe-z": lambda b: app.need().probe_z(),
        "/api/stop": lambda b: app.need().stop(),
        "/api/pause": lambda b: app.need().pause(),
        "/api/resume": lambda b: app.need().resume(),
        "/api/jog/start": lambda b: app.need().jog_start(axis_of(b), 1 if b.get("dir", 1) > 0 else -1),
        "/api/jog/beat": lambda b: app.need().jog_beat(),
        "/api/jog/stop": lambda b: app.need().jog_stop(),
        "/api/jog/step": lambda b: app.need().jog_step(axis_of(b), float(b.get("mm", 0))),
        "/api/job/run": lambda b: app.need().run_job(),
    }

    class Handler(BaseHTTPRequestHandler):
        server_version = "Swarf"

        def log_message(self, fmt, *args):
            pass  # keep the terminal quiet; the machine log has what matters

        def end_headers(self):
            # No framing by other sites (clickjacking), no MIME sniffing.
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            super().end_headers()

        def _json(self, code, obj):
            data = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _same_origin(self):
            origin = self.headers.get("Origin")
            host = self.headers.get("Host", "")
            if host not in (f"127.0.0.1:{port}", f"localhost:{port}"):
                return False  # blocks DNS-rebinding tricks
            return origin is None or origin in allowed_origins

        def do_GET(self):
            if not self._same_origin():
                return self._json(403, {"error": "Forbidden"})
            path = self.path.split("?", 1)[0]
            if path == "/api/events":
                return self._events()
            if path == "/api/ports":
                return self._json(200, {"ports": serialport.list_ports()})
            if path == "/api/job/preview":
                job = app.machine.job if app.machine else None
                return self._json(200, {"preview": job.check["preview"] if job else []})
            name = "index.html" if path == "/" else path.lstrip("/")
            file = (WEB / name).resolve()
            if WEB not in file.parents or not file.is_file():
                return self._json(404, {"error": "Not found"})
            data = file.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", mimetypes.guess_type(file.name)[0] or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(data)

        def _events(self):
            """Server-sent events: push the machine state whenever it changes."""
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            last, last_sent = None, 0.0
            try:
                while True:
                    snap = app.snapshot()
                    key = (id(app.machine), snap.get("version"))
                    if key != last or time.monotonic() - last_sent > 2:
                        self.wfile.write(f"data: {json.dumps(snap)}\n\n".encode())
                        self.wfile.flush()
                        last, last_sent = key, time.monotonic()
                    time.sleep(0.1)
            except (BrokenPipeError, ConnectionResetError, OSError):
                # The screen went away. A hold-to-jog stops itself via its heartbeat.
                return

        def do_POST(self):
            if not self._same_origin():
                return self._json(403, {"error": "Forbidden"})
            if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                return self._json(415, {"error": "JSON only"})
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if length < 0:
                return self._json(400, {"error": "Bad request"})
            if length > MAX_UPLOAD:
                return self._json(413, {"error": "File too large"})
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                return self._json(400, {"error": "Bad request"})
            path = self.path.split("?", 1)[0]
            try:
                if path == "/api/job/load":
                    check = app.need().load_job(str(body.get("name", "job.nc"))[:200], str(body.get("text", "")))
                    result = {k: v for k, v in check.items() if k not in ("lines", "preview")}
                    return self._json(200, {"ok": not check["errors"], **result})
                if path not in routes:
                    return self._json(404, {"error": "Not found"})
                routes[path](body)
                return self._json(200, {"ok": True})
            except MachineError as e:
                return self._json(409, {"error": str(e)})
            except (OSError, ValueError, TypeError) as e:
                return self._json(500, {"error": f"{type(e).__name__}: {e}"})

    return Handler


def main(argv=None):
    ap = argparse.ArgumentParser(prog="swarf", description="Swarf: open PCB milling from your browser.")
    ap.add_argument("--port", type=int, default=8765, help="web port (default 8765)")
    ap.add_argument("--connect", help="serial port to connect at start, or 'sim' for the simulated mill")
    ap.add_argument("--log-dir", default=str(Path.cwd() / "logs"),
                    help="where to save machine logs (default ./logs; they contain the board's ID)")
    args = ap.parse_args(argv)
    app = App(log_dir=args.log_dir)
    if args.connect:
        app.connect(args.connect)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(app, args.port))
    server.daemon_threads = True
    print(f"Swarf is running: open http://127.0.0.1:{args.port}/  (Ctrl-C to quit)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        app.disconnect()
        server.server_close()


if __name__ == "__main__":
    main()
